#!/usr/bin/env python3
"""米家香氛机 (xiaomi.diffuser.xw002) -> MQTT -> Home Assistant 桥接。

职责：
  * 常驻 BLE 连接（登录 -> F0 协议交换 -> 订阅上报 -> 自动重连）
  * 把氛围灯/电量/香薰机状态发布到 MQTT，并用 MQTT Discovery 自动建 HA 实体
  * 接收 HA 指令：氛围灯开关（siid3 piid1，BOOL）、亮度（siid3 piid2，UINT8）

安全约束：本桥接**只写 siid 3**；siid 2 / siid 4（含出香相关）默认永不写入。
Opt-in: set ENABLE_FRAGRANCE=1 to also accept the diffuser on/off command
(siid 2 piid 2, the "香薰机开关" switch). Spray time/interval (2.3/2.4),
siid 4 settings and quick spray stay disabled.

用法（所有凭据都从环境变量读取，不要写进仓库）：

  export MIOT_ADDR="<BLE_ADDRESS>"
  export MIOT_LTMK_FILE="$HOME/.config/xiaomi-diffuser/ltmk.txt"
  export MQTT_HOST="<MQTT_HOST>"
  export MQTT_USER="<MQTT_USER>"
  export MQTT_PASS="<MQTT_PASSWORD>"
  python3 bridge.py
"""
import asyncio, json, os, signal, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import paho.mqtt.client as mqtt
from miot_ble_specv2 import Client

LOG_DIR = os.environ.get("DIFFUSER_LOG_DIR", os.path.expanduser("~/Library/Logs"))
HEARTBEAT = os.path.join(LOG_DIR, "diffuser-ble.heartbeat")
PIDFILE = os.path.join(LOG_DIR, "diffuser-ble.pid")


def beat():
    """给 supervisor 的心跳：超过阈值没更新就认为卡死，会被强杀重启。"""
    try:
        with open(HEARTBEAT, "w") as f:
            f.write(str(time.time()))
    except Exception:
        pass


def write_pid():
    """把自身 PID 写给 supervisor（比按命令行 pgrep 精确，不会误杀无关进程）。"""
    try:
        with open(PIDFILE, "w") as f:
            f.write(str(os.getpid()))
    except Exception:
        pass


def _required(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        sys.exit("缺少必需的环境变量 %s（不要把凭据写进代码）" % name)
    return value


CFG = {
    "addr":     _required("MIOT_ADDR"),
    "key_file": os.environ.get(
        "MIOT_LTMK_FILE", os.path.expanduser("~/.config/xiaomi-diffuser/ltmk.txt")
    ),
    "host":     _required("MQTT_HOST"),
    "port":     int(os.environ.get("MQTT_PORT", "1883")),
    "user":     os.environ.get("MQTT_USER", ""),
    "passwd":   os.environ.get("MQTT_PASS", ""),
    "prefix":   os.environ.get("MQTT_PREFIX", "diffuser_ble"),
    "disc":     os.environ.get("HA_DISCOVERY_PREFIX", "homeassistant"),
    "poll":     int(os.environ.get("POLL_SECONDS", "30")),
    "dev_name": os.environ.get("DEVICE_NAME", "米家智能香氛机（本地蓝牙桥）"),
}
DEVICE = {
    "identifiers": ["xiaomi_diffuser_xw002"],
    "name": CFG["dev_name"],
    "manufacturer": "Xiaomi",
    "model": "xiaomi.diffuser.xw002",
}
P = CFG["prefix"]
TOPIC = {
    "avail":        f"{P}/status",
    "state":        f"{P}/ambient/state",
    "bright_state": f"{P}/ambient/brightness/state",
    "bright_cmd":   f"{P}/ambient/brightness/set",
    "cmd":          f"{P}/ambient/set",
    "battery":      f"{P}/battery/state",
    "fragrance":    f"{P}/fragrance/state",
    "fault":        f"{P}/fault/state",
    "charging":     f"{P}/charging/state",
    "frag_a":       f"{P}/fragrance/time_a/state",
    "frag_b":       f"{P}/fragrance/time_b/state",
    "color":        f"{P}/ambient/color/state",
    "rgb_state":    f"{P}/ambient/rgb/state",
    "rgb_set":      f"{P}/ambient/rgb/set",
    "release":      f"{P}/control/release",
    "frag_set":     f"{P}/fragrance/set",
    "frag_a_set":   f"{P}/fragrance/time_a/set",
    "frag_b_set":   f"{P}/fragrance/time_b/set",
    "set_a":        f"{P}/setting_a/state",
    "set_a_set":    f"{P}/setting_a/set",
    "set_b":        f"{P}/setting_b/state",
    "set_b_set":    f"{P}/setting_b/set",
    "auto_off":     f"{P}/light_auto_off/state",
    "auto_off_set": f"{P}/light_auto_off/set",
    "quick":        f"{P}/fragrance/quick",
}


class Bridge:
    def __init__(self, loop):
        self.loop = loop
        self.cmds = asyncio.Queue()
        self.state = {"on": None, "bright": None, "battery": None, "fragrance": None}
        self.tid = 0x8000
        self.cnt = 1
        self.paused_until = 0.0          # >now 时主动断开 BLE（把连接让给米家 App）
        self.ltmk = bytes.fromhex(open(CFG["key_file"]).read().strip())
        self.mq = mqtt.Client(client_id="diffuser_ble_bridge")
        self.mq.username_pw_set(CFG["user"], CFG["passwd"])
        # 进程异常退出时，broker 代发 offline，HA 实体立刻变灰而不是停留旧状态
        self.mq.will_set(TOPIC["avail"], "offline", retain=True)
        self.mq.reconnect_delay_set(min_delay=2, max_delay=60)
        self.mq.on_connect = self._on_connect
        self.mq.on_message = self._on_message

    # ---------------- MQTT ----------------
    def _on_connect(self, c, u, flags, rc):
        print(f"[mqtt] connected rc={rc}", flush=True)
        c.subscribe(TOPIC["cmd"]); c.subscribe(TOPIC["bright_cmd"])
        c.subscribe(TOPIC["rgb_set"]); c.subscribe(TOPIC["release"])
        if os.environ.get("ENABLE_FRAGRANCE") == "1":
            c.subscribe(TOPIC["frag_set"])   # diffuser on/off, siid 2 piid 2
        self.publish_discovery()

    def _on_message(self, c, u, msg):
        try:
            payload = msg.payload.decode().strip()
        except Exception:
            return
        self.loop.call_soon_threadsafe(self.cmds.put_nowait, (msg.topic, payload))

    def pub(self, topic, payload, retain=True):
        self.mq.publish(topic, payload, retain=retain)

    def publish_discovery(self):
        d = CFG["disc"]
        light = {
            "name": "氛围灯",
            "default_entity_id": "light.diffuser_ambient",
            "unique_id": "diffuser_xw002_ambient",
            "device": DEVICE,
            "availability_topic": TOPIC["avail"],
            "state_topic": TOPIC["state"],
            "command_topic": TOPIC["cmd"],
            "brightness_state_topic": TOPIC["bright_state"],
            "brightness_command_topic": TOPIC["bright_cmd"],
            "brightness_scale": 100,
            "supported_color_modes": ["rgb"],
            "rgb_state_topic": TOPIC["rgb_state"],
            "rgb_command_topic": TOPIC["rgb_set"],
            "rgb_state_template": "{{ value }}",
            "rgb_command_template": "{{ red }},{{ green }},{{ blue }}",
            "payload_on": "ON", "payload_off": "OFF",
            "optimistic": False,
            "qos": 0,
        }
        battery = {
            "name": "电量", "default_entity_id": "sensor.diffuser_battery",
            "unique_id": "diffuser_xw002_battery",
            "device": DEVICE, "availability_topic": TOPIC["avail"],
            "state_topic": TOPIC["battery"], "unit_of_measurement": "%",
            "device_class": "battery", "state_class": "measurement",
            "entity_category": "diagnostic",
        }
        fragrance = {
            "name": "香薰机开关", "default_entity_id": "switch.diffuser_fragrance",
            "unique_id": "diffuser_xw002_fragrance",
            "device": DEVICE, "availability_topic": TOPIC["avail"],
            "state_topic": TOPIC["fragrance"], "command_topic": TOPIC["frag_set"],
            "payload_on": "ON", "payload_off": "OFF", "state_on": "ON", "state_off": "OFF",
            "icon": "mdi:spray",
        }
        def mknum(name, oid, st, ct, mn, mx, stp):
            return {"name": name, "default_entity_id": oid, "unique_id": oid.replace(".", "_"),
                    "device": DEVICE, "availability_topic": TOPIC["avail"],
                    "state_topic": st, "command_topic": ct, "min": mn, "max": mx, "step": stp, "mode": "box"}
        def mksw(name, oid, st, ct, icon):
            return {"name": name, "default_entity_id": oid, "unique_id": oid.replace(".", "_"),
                    "device": DEVICE, "availability_topic": TOPIC["avail"],
                    "state_topic": st, "command_topic": ct,
                    "payload_on": "ON", "payload_off": "OFF", "state_on": "ON", "state_off": "OFF", "icon": icon}
        writable = {
            "switch/diffuser_fragrance": fragrance,
            "number/diffuser_fragrance_time_a": mknum("出香参数1（时长）", "number.diffuser_fragrance_time_a", TOPIC["frag_a"], TOPIC["frag_a_set"], 2, 6, 1),
            "number/diffuser_fragrance_time_b": mknum("出香参数2（间隔）", "number.diffuser_fragrance_time_b", TOPIC["frag_b"], TOPIC["frag_b_set"], 10, 20, 5),
            "switch/diffuser_setting_a": mksw("其他设置 A", "switch.diffuser_setting_a", TOPIC["set_a"], TOPIC["set_a_set"], "mdi:tune"),
            "switch/diffuser_setting_b": mksw("其他设置 B", "switch.diffuser_setting_b", TOPIC["set_b"], TOPIC["set_b_set"], "mdi:tune"),
            "switch/diffuser_light_auto_off": mksw("氛围灯自动关闭", "switch.diffuser_light_auto_off", TOPIC["auto_off"], TOPIC["auto_off_set"], "mdi:lightbulb-auto-outline"),
        }
        ro = lambda name, oid, topic, **kw: dict(
            {"name": name, "default_entity_id": oid, "unique_id": oid.replace(".", "_"),
             "device": DEVICE, "availability_topic": TOPIC["avail"],
             "state_topic": topic, "entity_category": "diagnostic"}, **kw)
        extra = {
            "binary_sensor/diffuser_fault": ro("设备故障", "binary_sensor.diffuser_fault", TOPIC["fault"],
                                               device_class="problem", payload_on="ON", payload_off="OFF"),
            "sensor/diffuser_charging": ro("充电状态", "sensor.diffuser_charging", TOPIC["charging"]),
            "sensor/diffuser_color": ro("氛围灯颜色(原始值)", "sensor.diffuser_color", TOPIC["color"]),
        }
        for path, cfg in extra.items():
            self.pub(f"{d}/{path}/config", json.dumps(cfg))
        self.pub(f"{d}/button/diffuser_release_ble/config", json.dumps({
            "name": "释放蓝牙连接（用米家）",
            "default_entity_id": "button.diffuser_release_ble",
            "unique_id": "diffuser_release_ble",
            "device": DEVICE,
            "availability_topic": TOPIC["avail"],
            "command_topic": TOPIC["release"],
            "payload_press": "10",
            "entity_category": "diagnostic",
            "icon": "mdi:bluetooth-off",
        }))
        for path, cfg in writable.items():
            self.pub(f"{d}/{path}/config", json.dumps(cfg))
        self.pub(f"{d}/button/diffuser_quick_fragrance/config", json.dumps({
            "name": "快速出香", "default_entity_id": "button.diffuser_quick_fragrance",
            "unique_id": "diffuser_quick_fragrance", "device": DEVICE,
            "availability_topic": TOPIC["avail"], "command_topic": TOPIC["quick"],
            "payload_press": "PRESS", "icon": "mdi:spray",
        }))
        # 旧的只读实体下架（空载荷 = HA 删除）
        for old in ("binary_sensor/diffuser_fragrance",
                    "sensor/diffuser_fragrance_time_a", "sensor/diffuser_fragrance_time_b"):
            self.pub(f"{d}/{old}/config", "")
        self.pub(f"{d}/light/diffuser_ambient/config", json.dumps(light))
        self.pub(f"{d}/sensor/diffuser_battery/config", json.dumps(battery))
        print("[mqtt] discovery published", flush=True)

    # ---------------- 状态 ----------------
    def on_props(self, siid, piid, vtype, value):
        """设备主动上报"""
        if not isinstance(value, int):
            return
        if (siid, piid) == (3, 1):
            self.state["on"] = bool(value); self.pub(TOPIC["state"], "ON" if value else "OFF")
        elif (siid, piid) == (3, 2):
            self.state["bright"] = value; self.pub(TOPIC["bright_state"], str(value))
        elif (siid, piid) == (5, 1):
            self.state["battery"] = value; self.pub(TOPIC["battery"], str(value))
        elif (siid, piid) == (2, 2):
            self.state["fragrance"] = bool(value); self.pub(TOPIC["fragrance"], "ON" if value else "OFF")
        elif (siid, piid) == (2, 1):
            self.pub(TOPIC["fault"], "ON" if value else "OFF")
        elif (siid, piid) == (2, 3):
            self.pub(TOPIC["frag_a"], str(value))
        elif (siid, piid) == (2, 4):
            self.pub(TOPIC["frag_b"], str(value))
        elif (siid, piid) == (3, 3):
            self.pub(TOPIC["color"], str(value))
            self.pub(TOPIC["rgb_state"], "%d,%d,%d" % ((value >> 16) & 255, (value >> 8) & 255, value & 255))
        elif (siid, piid) == (5, 2):
            self.pub(TOPIC["charging"], str(value))
        elif (siid, piid) == (4, 1):
            self.pub(TOPIC["set_a"], "ON" if value else "OFF")
        elif (siid, piid) == (4, 2):
            self.pub(TOPIC["set_b"], "ON" if value else "OFF")
        elif (siid, piid) == (4, 3):
            self.pub(TOPIC["auto_off"], "ON" if value else "OFF")

    async def read_state(self, cl):
        """只读 siid3/piid1、siid3/piid2、siid5/piid1（安全）"""
        for siid, piid in ((3, 1), (3, 2), (5, 1), (2, 2), (4, 1), (4, 2), (4, 3)):
            tid = self.tid; self.tid += 1
            r = await cl.req(cl.get_pkt(tid, [(siid, piid)]), tid, self.cnt)
            self.cnt = (self.cnt + 1) % 0x8000
            if not r:
                continue
            for p in r.get("props", []):
                if len(p) == 5 and p[2] == "ok":
                    self.on_props(p[0], p[1], p[3], p[4])

    async def handle_cmd(self, cl, topic, payload):
        if topic == TOPIC["cmd"]:
            on = payload.upper() in ("ON", "1", "TRUE")
            tid = self.tid; self.tid += 1
            pkt = cl.set_pkt(tid, [(3, 1, 0x0001, b"\x01" if on else b"\x00")])
            r = await cl.req(pkt, tid, self.cnt); self.cnt = (self.cnt + 1) % 0x8000
            ok = bool(r and r.get("props") and r["props"][0][-1] == "code=0")
            print(f"[cmd] ambient {'ON' if on else 'OFF'} → {'ok' if ok else 'fail %s' % r}", flush=True)
            if ok:
                self.on_props(3, 1, "bool", 1 if on else 0)
        elif topic == TOPIC["bright_cmd"]:
            try: v = max(0, min(100, int(float(payload))))
            except Exception: return
            tid = self.tid; self.tid += 1
            pkt = cl.set_pkt(tid, [(3, 2, 0x1001, bytes([v]))])
            r = await cl.req(pkt, tid, self.cnt); self.cnt = (self.cnt + 1) % 0x8000
            ok = bool(r and r.get("props") and r["props"][0][-1] == "code=0")
            print(f"[cmd] brightness {v} → {'ok' if ok else 'fail %s' % r}", flush=True)
            if ok:
                self.on_props(3, 2, "uint8", v)
        elif topic == TOPIC["rgb_set"]:
            try:
                s = payload.strip().lstrip("#").replace(" ", "")
                if "," in s:
                    r, g, b = [int(float(x)) for x in s.split(",")[:3]]
                else:
                    r, g, b = [int(s[i:i + 2], 16) for i in (0, 2, 4)]
            except Exception:
                return
            r, g, b = (max(0, min(255, x)) for x in (r, g, b))
            val = (r << 16) | (g << 8) | b
            tid = self.tid; self.tid += 1
            pkt = cl.set_pkt(tid, [(3, 3, 0x5004, val.to_bytes(4, "little"))])
            res = await cl.req(pkt, tid, self.cnt); self.cnt = (self.cnt + 1) % 0x8000
            ok = bool(res and res.get("props") and res["props"][0][-1] == "code=0")
            print(f"[cmd] color {r},{g},{b} (0x{val:06X}) → {'ok' if ok else 'fail %s' % res}", flush=True)
            if ok:
                self.on_props(3, 3, "uint32", val)
        elif topic == TOPIC["frag_set"]:
            on = payload.upper() in ("ON", "1", "TRUE")
            tid = self.tid; self.tid += 1
            r = await cl.req(cl.set_pkt(tid, [(2, 2, 0x0001, b"\x01" if on else b"\x00")]), tid, self.cnt)
            self.cnt = (self.cnt + 1) % 0x8000
            ok = bool(r and r.get("props") and r["props"][0][-1] == "code=0")
            print("[cmd] 香薰机开关 %s -> %s" % ("ON" if on else "OFF", "ok" if ok else "fail %s" % r), flush=True)
            if ok: self.on_props(2, 2, "bool", 1 if on else 0)
        elif topic in (TOPIC["frag_a_set"], TOPIC["frag_b_set"]):
            try: v = int(float(payload))
            except Exception: return
            siid, piid = (2, 3) if topic == TOPIC["frag_a_set"] else (2, 4)
            tid = self.tid; self.tid += 1
            r = await cl.req(cl.set_pkt(tid, [(siid, piid, 0x1001, bytes([v]))]), tid, self.cnt)
            self.cnt = (self.cnt + 1) % 0x8000
            ok = bool(r and r.get("props") and r["props"][0][-1] == "code=0")
            print("[cmd] 出香参数 %d.%d = %d -> %s" % (siid, piid, v, "ok" if ok else "fail %s" % r), flush=True)
            if ok: self.on_props(siid, piid, "uint8", v)
        elif topic in (TOPIC["set_a_set"], TOPIC["set_b_set"], TOPIC["auto_off_set"]):
            on = payload.upper() in ("ON", "1", "TRUE")
            piid = {TOPIC["set_a_set"]: 1, TOPIC["set_b_set"]: 2, TOPIC["auto_off_set"]: 3}[topic]
            tid = self.tid; self.tid += 1
            r = await cl.req(cl.set_pkt(tid, [(4, piid, 0x0001, b"\x01" if on else b"\x00")]), tid, self.cnt)
            self.cnt = (self.cnt + 1) % 0x8000
            ok = bool(r and r.get("props") and r["props"][0][-1] == "code=0")
            print("[cmd] 其他设置 4.%d = %s -> %s" % (piid, "ON" if on else "OFF", "ok" if ok else "fail %s" % r), flush=True)
            if ok: self.on_props(4, piid, "bool", 1 if on else 0)
        elif topic == TOPIC["quick"]:
            tid = self.tid; self.tid += 1
            r = await cl.req(cl.action_pkt(tid, 4, 1), tid, self.cnt)
            self.cnt = (self.cnt + 1) % 0x8000
            print("[cmd] 快速出香 4.aiid1 -> %s" % r, flush=True)
        elif topic == TOPIC["release"]:
            try:
                minutes = max(1.0, min(720.0, float(payload or 10)))
            except Exception:
                minutes = 10.0
            self.paused_until = time.monotonic() + minutes * 60
            print(f"[cmd] 释放蓝牙连接 {minutes:.0f} 分钟（这段时间米家 App 可以用）", flush=True)

    # ---------------- 主循环 ----------------
    async def run(self):
        write_pid()
        while True:
            if self.paused_until and time.monotonic() < self.paused_until:
                remain = self.paused_until - time.monotonic()
                self.pub(TOPIC["avail"], "offline")
                print(f"[ble] 已释放连接，{remain/60:.1f} 分钟后重连", flush=True)
                await asyncio.sleep(min(60.0, remain))
                continue
            self.paused_until = 0.0
            try:
                cl = Client(CFG["addr"], self.ltmk)
                cl.on_props = self.on_props
                await cl.connect()
                print("[ble] connected + logged in", flush=True)
                beat()
                self.pub(TOPIC["avail"], "online")
                await asyncio.sleep(1.5)          # 收初始上报
                await self.read_state(cl); beat()
                last = time.monotonic()
                while True:
                    try:
                        topic, payload = await asyncio.wait_for(self.cmds.get(), timeout=2.0)
                        await self.handle_cmd(cl, topic, payload)
                    except asyncio.TimeoutError:
                        pass
                    if self.paused_until:
                        await cl.close()
                        break          # 跳到外层：上面的 paused_until 分支会等够时间再重连
                    if time.monotonic() - last >= CFG["poll"]:
                        await self.read_state(cl); beat()
                        self.pub(TOPIC["avail"], "online")     # 重申在线：防止别的发布者留下 stale offline
                        last = time.monotonic()
            except Exception as e:
                print(f"[ble] error: {type(e).__name__}: {e}", flush=True)
                self.pub(TOPIC["avail"], "offline")
                await asyncio.sleep(5)


async def amain():
    loop = asyncio.get_event_loop()
    br = Bridge(loop)
    br.mq.connect(CFG["host"], CFG["port"], 30)
    br.mq.loop_start()
    stop = asyncio.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    task = asyncio.create_task(br.run())
    await stop.wait()
    task.cancel()
    br.pub(TOPIC["avail"], "offline")
    br.mq.loop_stop(); br.mq.disconnect()


if __name__ == "__main__":
    asyncio.run(amain())
