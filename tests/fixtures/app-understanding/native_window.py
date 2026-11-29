"""Original native X11 bitmap app, confined with its own fixture control pipe.

The control map is not exposed. Captures read actual X server window pixels;
pointer commands deliver X11 events to this one fixture window.
"""

import base64
import ctypes as C
import hashlib
import json
import struct
import sys
import zlib
from pathlib import Path

W, H = 640, 360
x = C.CDLL("libX11.so.6")
libc = C.CDLL(None)


class XImage(C.Structure):
    _fields_ = [
        ("width", C.c_int),
        ("height", C.c_int),
        ("xoffset", C.c_int),
        ("format", C.c_int),
        ("data", C.c_void_p),
        ("byte_order", C.c_int),
        ("bitmap_unit", C.c_int),
        ("bitmap_bit_order", C.c_int),
        ("bitmap_pad", C.c_int),
        ("depth", C.c_int),
        ("bytes_per_line", C.c_int),
        ("bits_per_pixel", C.c_int),
        ("red_mask", C.c_ulong),
        ("green_mask", C.c_ulong),
        ("blue_mask", C.c_ulong),
    ]


class Button(C.Structure):
    _fields_ = [
        ("type", C.c_int),
        ("serial", C.c_ulong),
        ("send_event", C.c_int),
        ("display", C.c_void_p),
        ("window", C.c_ulong),
        ("root", C.c_ulong),
        ("subwindow", C.c_ulong),
        ("time", C.c_ulong),
        ("x", C.c_int),
        ("y", C.c_int),
        ("x_root", C.c_int),
        ("y_root", C.c_int),
        ("state", C.c_uint),
        ("button", C.c_uint),
        ("same_screen", C.c_int),
    ]


class Event(C.Union):
    _fields_ = [("type", C.c_int), ("button", Button), ("pad", C.c_long * 24)]


class Attributes(C.Structure):
    _fields_ = [
        ("background_pixmap", C.c_ulong),
        ("background_pixel", C.c_ulong),
        ("border_pixmap", C.c_ulong),
        ("border_pixel", C.c_ulong),
        ("bit_gravity", C.c_int),
        ("win_gravity", C.c_int),
        ("backing_store", C.c_int),
        ("backing_planes", C.c_ulong),
        ("backing_pixel", C.c_ulong),
        ("save_under", C.c_int),
        ("event_mask", C.c_long),
        ("do_not_propagate_mask", C.c_long),
        ("override_redirect", C.c_int),
        ("colormap", C.c_ulong),
        ("cursor", C.c_ulong),
    ]


def bind(name, result, *arguments):
    function = getattr(x, name)
    function.restype, function.argtypes = result, arguments
    return function


ptr, integer, ulong = C.c_void_p, C.c_int, C.c_ulong
open_display = bind("XOpenDisplay", ptr, C.c_char_p)
default_screen = bind("XDefaultScreen", integer, ptr)
root_window = bind("XRootWindow", ulong, ptr, integer)
create_window = bind(
    "XCreateSimpleWindow",
    ulong,
    ptr,
    ulong,
    integer,
    integer,
    C.c_uint,
    C.c_uint,
    C.c_uint,
    ulong,
    ulong,
)
create_gc = bind("XCreateGC", ptr, ptr, ulong, ulong, ptr)
select_input = bind("XSelectInput", integer, ptr, ulong, C.c_long)
map_window = bind("XMapRaised", integer, ptr, ulong)
store_name = bind("XStoreName", integer, ptr, ulong, C.c_char_p)
sync = bind("XSync", integer, ptr, integer)
pending = bind("XPending", integer, ptr)
next_event = bind("XNextEvent", integer, ptr, C.POINTER(Event))
send_event = bind("XSendEvent", integer, ptr, ulong, integer, C.c_long, C.POINTER(Event))
default_visual = bind("XDefaultVisual", ptr, ptr, integer)
default_depth = bind("XDefaultDepth", integer, ptr, integer)
create_image = bind(
    "XCreateImage",
    C.POINTER(XImage),
    ptr,
    ptr,
    C.c_uint,
    integer,
    integer,
    ptr,
    C.c_uint,
    C.c_uint,
    integer,
    integer,
)
put_image = bind(
    "XPutImage",
    integer,
    ptr,
    ulong,
    ptr,
    C.POINTER(XImage),
    integer,
    integer,
    integer,
    integer,
    C.c_uint,
    C.c_uint,
)
get_image = bind(
    "XGetImage", C.POINTER(XImage), ptr, ulong, integer, integer, C.c_uint, C.c_uint, ulong, integer
)
destroy_image = bind("XDestroyImage", integer, C.POINTER(XImage))
close_display = bind("XCloseDisplay", integer, ptr)
libc.malloc.restype, libc.malloc.argtypes = ptr, [C.c_size_t]


def chunk(kind, data):
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def main():
    display = open_display(None)
    if not display:
        raise RuntimeError("Native fixture requires its admitted private display")
    try:
        screen = default_screen(display)
        window = create_window(display, root_window(display, screen), 50, 50, W, H, 0, 0, 0xFFFFFF)
        gc = create_gc(display, window, 0, None)
        attributes = Attributes()
        attributes.override_redirect = 1
        bind("XChangeWindowAttributes", integer, ptr, ulong, ulong, C.POINTER(Attributes))(
            display, window, 1 << 9, C.byref(attributes)
        )
        select_input(display, window, (1 << 2) | (1 << 15))
        store_name(display, window, b"Potbot native visual benchmark")
        map_window(display, window)
        sync(display, 0)
        state = "Ready"

        def render():
            raw = Path(
                "native-ready.bgra" if state == "Ready" else "native-saved.bgra"
            ).read_bytes()
            if len(raw) != W * H * 4 or default_depth(display, screen) != 24:
                raise RuntimeError("Unsupported native fixture raster")
            data = libc.malloc(len(raw))
            C.memmove(data, raw, len(raw))
            image = create_image(
                display, default_visual(display, screen), 24, 2, 0, data, W, H, 32, 0
            )
            put_image(display, window, gc, image, 0, 0, 0, 0, W, H)
            sync(display, 0)
            destroy_image(image)

        render()
        for line in sys.stdin:
            if len(line) > 4096:
                raise ValueError("Native fixture input exceeds bound")
            request = json.loads(line)
            command = request["command"]
            op = command["op"]
            if op == "input.pointer":
                if (
                    command["action"] != "click"
                    or not 0 <= command["x"] < W
                    or not 0 <= command["y"] < H
                ):
                    raise ValueError("Native fixture input is outside its window")
                event = Event()
                event.button = Button(
                    4,
                    0,
                    1,
                    display,
                    window,
                    root_window(display, screen),
                    0,
                    0,
                    int(command["x"]),
                    int(command["y"]),
                    0,
                    0,
                    0,
                    1,
                    1,
                )
                send_event(display, window, 0, 1 << 2, C.byref(event))
                sync(display, 0)
            while pending(display):
                event = Event()
                next_event(display, C.byref(event))
                if (
                    event.type == 4
                    and 180 <= event.button.x <= 460
                    and 125 <= event.button.y <= 215
                ):
                    state = "Native action verified"
                    render()
                elif event.type == 12:
                    render()
            if op == "sample":
                image = get_image(display, window, 0, 0, W, H, 0xFFFFFFFF, 2)
                try:
                    fmt = image.contents
                    if (
                        fmt.bits_per_pixel != 32
                        or fmt.byte_order != 0
                        or fmt.red_mask != 0xFF0000
                        or fmt.bytes_per_line != W * 4
                    ):
                        raise RuntimeError("Unsupported native capture geometry")
                    raw = C.string_at(fmt.data, W * H * 4)
                    rgb = bytearray(W * H * 3)
                    rgb[0::3], rgb[1::3], rgb[2::3] = raw[2::4], raw[1::4], raw[0::4]
                    rows = b"".join(b"\0" + rgb[y * W * 3 : (y + 1) * W * 3] for y in range(H))
                    png = (
                        b"\x89PNG\r\n\x1a\n"
                        + chunk(b"IHDR", struct.pack(">IIBBBBB", W, H, 8, 2, 0, 0, 0))
                        + chunk(b"IDAT", zlib.compress(rows))
                        + chunk(b"IEND", b"")
                    )
                    result = {
                        "frame": {
                            "mime": "image/png",
                            "base64": base64.b64encode(png).decode(),
                            "sha256": hashlib.sha256(png).hexdigest(),
                            "bytes": len(png),
                        }
                    }
                finally:
                    destroy_image(image)
            elif op == "interactive":
                result = {"elements": []}
            elif op == "state":
                result = {"result": state, "engine": "native-x11-fixture"}
            elif op == "input.pointer":
                result = {"sent": True}
            else:
                raise ValueError("Unsupported native fixture command")
            print(json.dumps({"id": request["id"], "ok": True, "result": result}), flush=True)
    finally:
        close_display(display)


if __name__ == "__main__":
    main()
