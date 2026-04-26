#!/usr/bin/env python3
"""
ipad2Arch — Turn an iPad + Apple Pencil into a Linux drawing tablet.

Usage:
    sudo python3 server.py [--host 0.0.0.0] [--port 8765] [--width 1920] [--height 1080]

Prerequisites:
    sudo pacman -S python-websockets python-evdev
    sudo modprobe uinput
"""

import argparse
import asyncio
import http
import struct
import pathlib
from functools import partial

from websockets.asyncio.server import serve
from evdev import UInput, ecodes, AbsInfo

# ── Virtual tablet device ────────────────────────────────────────────────

def create_tablet(width: int, height: int) -> UInput:
    """Create a uinput device that looks like an absolute pen tablet."""
    capabilities = {
        ecodes.EV_ABS: [
            (ecodes.ABS_X, AbsInfo(0, 0, width, 0, 0, 100)),
            (ecodes.ABS_Y, AbsInfo(0, 0, height, 0, 0, 100)),
            (ecodes.ABS_PRESSURE, AbsInfo(0, 0, 8192, 0, 0, 0)),
            (ecodes.ABS_DISTANCE, AbsInfo(0, 0, 1, 0, 0, 0)),
            (ecodes.ABS_TILT_X, AbsInfo(0, -90, 90, 0, 0, 0)),
            (ecodes.ABS_TILT_Y, AbsInfo(0, -90, 90, 0, 0, 0)),
        ],
        ecodes.EV_KEY: [
            ecodes.BTN_TOOL_PEN,
            ecodes.BTN_TOUCH,
            ecodes.BTN_STYLUS,
        ],
    }
    return UInput(capabilities, name="iPad2Arch Virtual Tablet", vendor=0x056a, product=0x0357, bustype=ecodes.BUS_USB, input_props=[ecodes.INPUT_PROP_DIRECT])

def create_mouse() -> UInput:
    """Create a uinput device that acts like a standard relative mouse/trackpad."""
    capabilities = {
        ecodes.EV_REL: [
            ecodes.REL_X,
            ecodes.REL_Y,
            ecodes.REL_WHEEL,
            ecodes.REL_HWHEEL,
        ],
        ecodes.EV_KEY: [
            ecodes.BTN_LEFT,
            ecodes.BTN_RIGHT,
            ecodes.BTN_MIDDLE,
        ],
    }
    return UInput(capabilities, name="iPad2Arch Virtual Mouse", vendor=0x046d, product=0xc077, bustype=ecodes.BUS_USB)

# ── HTTP handler ─────────────────────────────────────────────────────────

HTML_PATH = pathlib.Path(__file__).parent / "index.html"

def process_request(connection, request):
    if request.headers.get("Upgrade", "").lower() == "websocket":
        return None
    body = HTML_PATH.read_text("utf-8")
    response = connection.respond(http.HTTPStatus.OK, body)
    response.headers["Content-Type"] = "text/html; charset=utf-8"
    return response

# ── Binary message format ────────────────────────────────────────────────
# [type:u8, x:f32, y:f32, pressure:f32, tiltX:f32, tiltY:f32] = 21 bytes
MSG_FMT = "<Bfffff"
MSG_SIZE = struct.calcsize(MSG_FMT)  # 21
TYPE_DOWN = 0
TYPE_MOVE = 1
TYPE_UP   = 2
TYPE_SCROLL = 3
TYPE_MOUSE_MOVE = 4
TYPE_MOUSE_DOWN = 5
TYPE_MOUSE_UP   = 6
TYPE_RESET      = 7
TYPE_HARD_RESET = 8

# ── WebSocket handler ────────────────────────────────────────────────────

async def handle_ws(tablet: UInput, mouse: UInput, width: int, height: int, ws):
    addr = ws.remote_address
    print(f"[+] Client connected: {addr}")
    pen_down = False
    w = tablet.write
    m = mouse.write
    EV_ABS = ecodes.EV_ABS
    EV_KEY = ecodes.EV_KEY
    EV_REL = ecodes.EV_REL
    EV_SYN = ecodes.EV_SYN
    ABS_X = ecodes.ABS_X
    ABS_Y = ecodes.ABS_Y
    ABS_P = ecodes.ABS_PRESSURE
    ABS_D = ecodes.ABS_DISTANCE
    ABS_TX = ecodes.ABS_TILT_X
    ABS_TY = ecodes.ABS_TILT_Y
    BTN_PEN = ecodes.BTN_TOOL_PEN
    BTN_TCH = ecodes.BTN_TOUCH
    BTN_STY = ecodes.BTN_STYLUS
    BTN_LEFT = ecodes.BTN_LEFT
    REL_X = ecodes.REL_X
    REL_Y = ecodes.REL_Y
    REL_W = ecodes.REL_WHEEL
    REL_HW = ecodes.REL_HWHEEL
    SYN = ecodes.SYN_REPORT

    def leave_pen_proximity() -> None:
        nonlocal pen_down
        w(EV_ABS, ABS_P, 0)
        w(EV_ABS, ABS_D, 1)
        w(EV_KEY, BTN_TCH, 0)
        w(EV_KEY, BTN_STY, 0)
        w(EV_KEY, BTN_PEN, 0)
        w(EV_SYN, SYN, 0)
        pen_down = False

    def rebuild_tablet() -> None:
        nonlocal tablet, w, pen_down
        old_tablet = tablet
        tablet = create_tablet(width, height)
        w = tablet.write
        pen_down = False
        try:
            old_tablet.close()
        except Exception:
            pass
        print(f"[i] Rebuilt tablet device: {tablet.device.path}")

    def reset_inputs(recreate_tablet: bool = False) -> None:
        leave_pen_proximity()
        m(EV_KEY, BTN_LEFT, 0)
        m(EV_SYN, SYN, 0)
        if recreate_tablet:
            rebuild_tablet()

    try:
        async for raw in ws:
            if not isinstance(raw, bytes) or len(raw) != MSG_SIZE:
                continue
            etype, nx, ny, np, ntx, nty = struct.unpack(MSG_FMT, raw)

            if etype == TYPE_RESET:
                reset_inputs()
                continue

            if etype == TYPE_HARD_RESET:
                reset_inputs(recreate_tablet=True)
                continue

            if etype == TYPE_SCROLL:
                leave_pen_proximity()
                if int(nx) != 0: m(EV_REL, REL_HW, int(nx))
                if int(ny) != 0: m(EV_REL, REL_W, int(ny))
                m(EV_SYN, SYN, 0)
                continue

            elif etype == TYPE_MOUSE_MOVE:
                leave_pen_proximity()
                rx, ry = round(nx), round(ny)
                if rx != 0: m(EV_REL, REL_X, rx)
                if ry != 0: m(EV_REL, REL_Y, ry)
                m(EV_SYN, SYN, 0)
                continue

            elif etype == TYPE_MOUSE_DOWN:
                leave_pen_proximity()
                m(EV_KEY, BTN_LEFT, 1)
                m(EV_SYN, SYN, 0)
                continue

            elif etype == TYPE_MOUSE_UP:
                leave_pen_proximity()
                m(EV_KEY, BTN_LEFT, 0)
                m(EV_SYN, SYN, 0)
                continue

            x = max(0, min(int(nx * width), width))
            y = max(0, min(int(ny * height), height))
            p = max(0, min(int(np * 8192), 8192))
            tx = max(-90, min(int(ntx), 90))
            ty = max(-90, min(int(nty), 90))

            if etype == TYPE_DOWN:
                pen_down = True
                
                # 1. Enter proximity
                w(EV_KEY, BTN_PEN, 1)
                w(EV_KEY, BTN_STY, 0)
                w(EV_ABS, ABS_D, 0)
                w(EV_ABS, ABS_X, x)
                w(EV_ABS, ABS_Y, y)
                w(EV_SYN, SYN, 0)
                
                # 2. Touch surface
                w(EV_KEY, BTN_TCH, 1)
                w(EV_ABS, ABS_P, p)
                w(EV_ABS, ABS_TX, tx)
                w(EV_ABS, ABS_TY, ty)
                w(EV_SYN, SYN, 0)

            elif etype == TYPE_MOVE and pen_down:
                w(EV_ABS, ABS_X, x)
                w(EV_ABS, ABS_Y, y)
                w(EV_ABS, ABS_P, p)
                w(EV_ABS, ABS_D, 0)
                w(EV_ABS, ABS_TX, tx)
                w(EV_ABS, ABS_TY, ty)
                w(EV_SYN, SYN, 0)

            elif etype == TYPE_UP and pen_down:
                leave_pen_proximity()

    except Exception as e:
        print(f"[!] Error: {e}")
    finally:
        reset_inputs()
        print(f"[-] Client disconnected: {addr}")

# ── Main ─────────────────────────────────────────────────────────────────

async def main():
    parser = argparse.ArgumentParser(description="ipad2Arch tablet server")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--width", type=int, default=1920)
    parser.add_argument("--height", type=int, default=1080)
    args = parser.parse_args()

    tablet = create_tablet(args.width, args.height)
    mouse = create_mouse()
    print(f"[✓] Virtual devices created:")
    print(f"    - {tablet.name} ({tablet.device.path})")
    print(f"    - {mouse.name} ({mouse.device.path})")
    print(f"    Resolution: {args.width}x{args.height}")

    handler = partial(handle_ws, tablet, mouse, args.width, args.height)

    async with serve(handler, args.host, args.port, process_request=process_request):
        print(f"[✓] Listening on http://{args.host}:{args.port}")
        await asyncio.get_running_loop().create_future()

if __name__ == "__main__":
    asyncio.run(main())
