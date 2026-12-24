import asyncio
import base64
import binascii
import secrets
import time
import urllib.parse
import uuid
import webbrowser
from importlib.resources import files
from pathlib import Path
from typing import NamedTuple

from aiohttp import web
from mcp import types
from mcp.server import Server
from mcp.server.stdio import stdio_server

_PACKAGE_FILES = files("sketchpad_mcp")

app = Server(
    "sketchpad-mcp",
    instructions=(
        "This server opens a drawing canvas in the user's browser and returns the sketch "
        "to the agent. Use open_canvas to receive the raw image, or describe_sketch to "
        "receive the image plus a prompt to produce a text description of it. Invoke "
        "either tool when the user's visual intent is "
        "ambiguous, when they want to sketch a UI layout or diagram, annotate an image, "
        "or communicate anything that is faster to draw than to describe in words. "
        "To let the user mark up an existing screenshot or image file, pass its absolute "
        "path as image_path: it opens on the canvas, the user draws on top of it, and the "
        "marked-up image comes back."
    ),
)

# Minted once per process and delivered to the page only via the URL passed to
# webbrowser.open, so other local processes that merely discover the port cannot
# authenticate against /state, /submit, or /cancel.
_SESSION_TOKEN = secrets.token_hex(16)
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_MAX_IMAGE_BYTES = 20 * 1024 * 1024


class _CanvasImage(NamedTuple):
    data: bytes
    mime_type: str


_session_active: bool = False
_runner: web.AppRunner | None = None
_port: int = 0
# Resolves to the base64 PNG on submit, or None if the user closed the canvas.
_pending_future: "asyncio.Future[str | None] | None" = None
_current_hint: str = ""
_current_call_id: str = ""
# Image the user is marking up in the current call; None for a plain sketch.
_current_image: _CanvasImage | None = None
_last_heartbeat: float = 0.0


# ---------------------------------------------------------------------------
# Loading an image to mark up
# ---------------------------------------------------------------------------

def _detect_image_type(data: bytes) -> str | None:
    """Return the MIME type of a supported image from its leading bytes."""
    if data.startswith(_PNG_MAGIC):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def _load_image(image_path: str) -> _CanvasImage:
    """Read and validate the image at image_path, raising ValueError if unusable."""
    # Checked before touching the filesystem: on Windows, merely opening a UNC path
    # makes the machine authenticate to whatever server the path names.
    if image_path[:2].replace("\\", "/") == "//":
        raise ValueError(
            f"image_path must be a local file, not a network path: {image_path}"
        )

    path = Path(image_path)
    if not path.is_absolute():
        raise ValueError(f"image_path must be an absolute path, got: {image_path!r}")

    try:
        if not path.exists():
            raise ValueError(f"image_path does not exist: {image_path}")
        if not path.is_file():
            raise ValueError(f"image_path is not a file: {image_path}")
        with path.open("rb") as f:
            data = f.read(_MAX_IMAGE_BYTES + 1)
    except OSError as exc:
        raise ValueError(
            f"Could not read image_path {image_path}: {exc.strerror or exc}"
        ) from exc

    if len(data) > _MAX_IMAGE_BYTES:
        raise ValueError(
            f"Image is too large (max {_MAX_IMAGE_BYTES // (1024 * 1024)} MB): {image_path}"
        )

    mime_type = _detect_image_type(data)
    if mime_type is None:
        raise ValueError(
            f"Not a supported image (PNG, JPEG, WebP, or GIF): {image_path}"
        )
    return _CanvasImage(data, mime_type)


# ---------------------------------------------------------------------------
# Persistent aiohttp canvas server
# ---------------------------------------------------------------------------

async def _serve_html(request: web.Request) -> web.Response:
    html = (_PACKAGE_FILES / "canvas.html").read_text(encoding="utf-8")
    return web.Response(text=html, content_type="text/html")


async def _serve_css(request: web.Request) -> web.Response:
    css = (_PACKAGE_FILES / "canvas.css").read_text(encoding="utf-8")
    return web.Response(text=css, content_type="text/css")


def _token_ok(request: web.Request) -> bool:
    supplied = request.headers.get("X-Canvas-Token") or request.query.get("token") or ""
    return secrets.compare_digest(supplied, _SESSION_TOKEN)


async def _handle_submit(request: web.Request) -> web.Response:
    global _pending_future

    if not _token_ok(request):
        return web.Response(status=403, text="Invalid or missing session token")

    if _pending_future is None or _pending_future.done():
        return web.Response(status=409, text="No active canvas session")

    try:
        body = await request.json()
    except Exception:
        return web.Response(status=400, text="Invalid JSON")

    if not isinstance(body, dict):
        return web.Response(status=400, text="Body must be a JSON object")

    image = body.get("image")
    if not isinstance(image, str) or not image:
        return web.Response(status=400, text="Missing or empty 'image' field")

    try:
        raw = base64.b64decode(image, validate=True)
    except (binascii.Error, ValueError):
        return web.Response(status=400, text="'image' is not valid base64")

    if not raw.startswith(_PNG_MAGIC):
        return web.Response(status=400, text="'image' is not a PNG")

    _pending_future.set_result(image)
    return web.Response(status=200, text="OK")


async def _handle_cancel(request: web.Request) -> web.Response:
    if not _token_ok(request):
        return web.Response(status=403, text="Invalid or missing session token")

    if _pending_future is not None and not _pending_future.done():
        _pending_future.set_result(None)
    return web.Response(status=200, text="OK")


async def _handle_state(request: web.Request) -> web.Response:
    global _last_heartbeat

    if not _token_ok(request):
        return web.Response(status=403, text="Invalid or missing session token")

    _last_heartbeat = time.monotonic()
    return web.json_response(
        {
            "hint": _current_hint,
            "call_id": _current_call_id,
            "has_image": _current_image is not None,
        }
    )


async def _handle_image(request: web.Request) -> web.Response:
    if not _token_ok(request):
        return web.Response(status=403, text="Invalid or missing session token")

    headers = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
    if _current_image is None:
        return web.Response(status=404, text="No image for this canvas", headers=headers)

    return web.Response(
        body=_current_image.data,
        content_type=_current_image.mime_type,
        headers=headers,
    )


def _build_app() -> web.Application:
    # Base64 PNG of a large pasted screenshot can far exceed aiohttp's 1 MiB default.
    http_app = web.Application(client_max_size=32 * 1024 * 1024)
    http_app.router.add_get("/", _serve_html)
    http_app.router.add_get("/canvas.css", _serve_css)
    http_app.router.add_post("/submit", _handle_submit)
    http_app.router.add_post("/cancel", _handle_cancel)
    http_app.router.add_get("/state", _handle_state)
    http_app.router.add_get("/image", _handle_image)
    return http_app


async def ensure_server_running() -> None:
    """Start the persistent aiohttp server on first call; no-op thereafter."""
    global _runner, _port
    if _runner is not None:
        return
    _runner = web.AppRunner(_build_app())
    await _runner.setup()
    site = web.TCPSite(_runner, "127.0.0.1", 0)
    await site.start()
    _port = _runner.addresses[0][1]



_IMAGE_PATH_SCHEMA = {
    "type": "string",
    "description": (
        "Optional absolute path to a local image (PNG, JPEG, WebP, or GIF, max 20 MB) "
        "for the user to draw on, such as a screenshot. It replaces whatever is "
        "currently on the canvas."
    ),
}


@app.list_tools()
async def list_tools() -> list[types.Tool]:
    return [
        types.Tool(
            name="open_canvas",
            description=(
                "Opens a drawing canvas in the user's browser for them to sketch. "
                "Use when the user's visual description is ambiguous, when they want "
                "to sketch a UI/layout, or when they explicitly ask to draw. "
                "Pass image_path to open a screenshot or other image for them to mark "
                "up, e.g. to circle what is wrong or point at what to change. "
                "Returns the resulting image."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "hint": {
                        "type": "string",
                        "description": "Optional reminder shown above the canvas.",
                    },
                    "image_path": _IMAGE_PATH_SCHEMA,
                },
            },
        ),
        types.Tool(
            name="describe_sketch",
            description=(
                "Opens a drawing canvas in the user's browser, then returns the sketch "
                "image together with a prompt instructing the agent to describe it in "
                "text. Use instead of open_canvas when a reusable text description of "
                "the sketch is useful alongside the image — e.g. to save to a file or "
                "pass to a later non-vision step. Pass image_path to have the user mark up "
                "an existing screenshot or image. Requires a vision-capable agent."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "hint": {
                        "type": "string",
                        "description": "Optional reminder shown above the canvas.",
                    },
                    "image_path": _IMAGE_PATH_SCHEMA,
                },
            },
        ),
    ]



@app.call_tool()
async def call_tool(name: str, arguments: dict) -> list[types.ContentBlock]:
    global _session_active, _current_hint, _current_call_id, _current_image
    global _pending_future

    if name not in ("open_canvas", "describe_sketch"):
        raise ValueError(f"Unknown tool: {name}")

    if _session_active:
        raise RuntimeError(
            "A canvas session is already open. "
            "Please submit or close the existing canvas before opening a new one."
        )

    # Claimed before the first await so two concurrent calls can't both get in.
    _session_active = True

    try:
        arguments = arguments or {}
        hint = arguments.get("hint", "")
        image_path = arguments.get("image_path")

        # Validate first: a bad path should fail without opening a browser tab.
        image = None
        if image_path is not None:
            image = await asyncio.to_thread(_load_image, image_path)

        await ensure_server_running()

        # The page reacts to a new call_id, so everything it reads goes in first.
        _current_image = image
        _current_hint = hint
        _current_call_id = uuid.uuid4().hex
        _pending_future = asyncio.get_running_loop().create_future()

        tab_alive = (time.monotonic() - _last_heartbeat) < 8.0
        if not tab_alive:
            params = {"token": _SESSION_TOKEN}
            if hint:
                params["hint"] = hint
            qs = "?" + urllib.parse.urlencode(params)
            webbrowser.open(f"http://127.0.0.1:{_port}/{qs}")

        try:
            base64_png = await asyncio.wait_for(_pending_future, timeout=600)
        except asyncio.TimeoutError:
            raise RuntimeError(
                "Canvas timed out after 600 seconds with no submission."
            )
    finally:
        _current_image = None
        _session_active = False

    if base64_png is None:
        return [
            types.TextContent(
                type="text",
                text=(
                    "The user closed the canvas without submitting a sketch. "
                    "This is not an error — they chose not to draw. Continue the "
                    "conversation without the sketch, or ask how they'd like to proceed."
                ),
            )
        ]

    if name == "open_canvas":
        return [types.ImageContent(type="image", data=base64_png, mimeType="image/png")]

    submitted = (
        "The user has submitted a sketch. "
        if image is None
        else "The user has marked up the image you opened. "
    )
    return [
        types.ImageContent(type="image", data=base64_png, mimeType="image/png"),
        types.TextContent(
            type="text",
            text=(
                f"{submitted}"
                "Please describe it in detail — focus on the layout, shapes, labels, "
                "and any visual intent that would help understand what they want to build or communicate."
            ),
        ),
    ]


async def main() -> None:
    async with stdio_server() as (read_stream, write_stream):
        await app.run(read_stream, write_stream, app.create_initialization_options())


def cli() -> None:
    """Synchronous entry point for the sketchpad-mcp console script."""
    asyncio.run(main())


if __name__ == "__main__":
    cli()
