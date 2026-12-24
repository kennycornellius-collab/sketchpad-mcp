import asyncio
import base64

import pytest
from mcp import types

import sketchpad_mcp.server as server

TOKEN_HEADER = {"X-Canvas-Token": server._SESSION_TOKEN}
PNG = server._PNG_MAGIC + b"\x00" * 16
VALID_PNG_B64 = base64.b64encode(PNG).decode()

FORMATS = [
    pytest.param(PNG, "image/png", id="png"),
    pytest.param(b"\xff\xd8\xff\xe0" + b"\x00" * 16, "image/jpeg", id="jpeg"),
    pytest.param(b"RIFF\x10\x00\x00\x00WEBPVP8 ", "image/webp", id="webp"),
    pytest.param(b"GIF87a" + b"\x00" * 16, "image/gif", id="gif87a"),
    pytest.param(b"GIF89a" + b"\x00" * 16, "image/gif", id="gif89a"),
]


@pytest.fixture
def png_file(tmp_path):
    path = tmp_path / "shot.png"
    path.write_bytes(PNG)
    return path


@pytest.fixture
def opened(monkeypatch):
    """Stub the browser and port binding; returns the URLs that would have opened."""
    urls: list[str] = []
    monkeypatch.setattr(server.webbrowser, "open", lambda url: urls.append(url) or True)

    async def fake_ensure_server_running() -> None:
        return None

    monkeypatch.setattr(server, "ensure_server_running", fake_ensure_server_running)
    return urls


@pytest.fixture
async def client(aiohttp_client):
    return await aiohttp_client(server._build_app())


async def _start_call(name: str, arguments: dict) -> asyncio.Task:
    """Start call_tool and wait until it is waiting on the user."""
    task = asyncio.create_task(server.call_tool(name, arguments))
    while not task.done():
        fut = server._pending_future
        if fut is not None and not fut.done():
            return task
        await asyncio.sleep(0.001)
    await task  # surface the failure
    raise AssertionError("call_tool finished without waiting for the user")


def _assert_idle() -> None:
    assert server._session_active is False
    assert server._current_image is None


# ---------------------------------------------------------------------------
# _load_image
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("data,mime_type", FORMATS)
def test_supported_formats_are_detected_by_content(tmp_path, data, mime_type):
    path = tmp_path / "misleading.txt"
    path.write_bytes(data)
    assert server._load_image(str(path)) == (data, mime_type)


@pytest.mark.parametrize("data", [
    pytest.param(b"", id="empty"),
    pytest.param(b"just some text", id="text"),
    pytest.param(b'<svg xmlns="http://www.w3.org/2000/svg"/>', id="svg"),
    pytest.param(b"RIFF\x10\x00\x00\x00WAVEfmt ", id="riff-but-not-webp"),
])
def test_unsupported_content_is_rejected(tmp_path, data):
    path = tmp_path / "fake.png"
    path.write_bytes(data)
    with pytest.raises(ValueError, match="Not a supported image"):
        server._load_image(str(path))


def test_missing_file_is_rejected(tmp_path):
    with pytest.raises(ValueError, match="does not exist"):
        server._load_image(str(tmp_path / "nope.png"))


def test_directory_is_rejected(tmp_path):
    with pytest.raises(ValueError, match="not a file"):
        server._load_image(str(tmp_path))


def test_unreadable_file_is_rejected(png_file, monkeypatch):
    def deny(*args, **kwargs):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(server.Path, "open", deny)
    with pytest.raises(ValueError, match="Could not read.*Permission denied"):
        server._load_image(str(png_file))


def test_size_limit(png_file, monkeypatch):
    monkeypatch.setattr(server, "_MAX_IMAGE_BYTES", len(PNG))
    assert server._load_image(str(png_file)).data == PNG

    png_file.write_bytes(PNG + b"\x00")
    with pytest.raises(ValueError, match="too large"):
        server._load_image(str(png_file))


def test_size_limit_is_20_mb():
    assert server._MAX_IMAGE_BYTES == 20 * 1024 * 1024


@pytest.mark.parametrize("path", ["shot.png", "./shot.png", "../shot.png", "~/shot.png", ""])
def test_relative_path_is_rejected(path):
    with pytest.raises(ValueError, match="absolute path"):
        server._load_image(path)


@pytest.mark.parametrize("path", [
    r"\\server\share\shot.png",
    "//server/share/shot.png",
    r"\/server\share\shot.png",
    r"/\server\share\shot.png",
    r"\\?\UNC\server\share\shot.png",
])
def test_network_path_is_rejected_without_touching_it(path, monkeypatch):
    def fail(*args, **kwargs):
        raise AssertionError("network path was accessed")

    monkeypatch.setattr(server.Path, "exists", fail)
    monkeypatch.setattr(server.Path, "open", fail)
    with pytest.raises(ValueError, match="network path"):
        server._load_image(path)


# ---------------------------------------------------------------------------
# GET /image and /state
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("headers", [{}, {"X-Canvas-Token": "0" * 32}])
async def test_image_requires_token(client, headers):
    server._current_image = server._CanvasImage(PNG, "image/png")
    resp = await client.get("/image", headers=headers)
    assert resp.status == 403
    assert await resp.read() != PNG


async def test_image_is_404_when_there_is_none(client):
    resp = await client.get("/image", headers=TOKEN_HEADER)
    assert resp.status == 404
    assert resp.headers["Cache-Control"] == "no-store"


@pytest.mark.parametrize("data,mime_type", FORMATS)
async def test_image_is_served_uncached(client, data, mime_type):
    server._current_image = server._CanvasImage(data, mime_type)
    resp = await client.get("/image", headers=TOKEN_HEADER)
    assert resp.status == 200
    assert await resp.read() == data
    assert resp.headers["Content-Type"] == mime_type
    assert resp.headers["Cache-Control"] == "no-store"


async def test_state_reports_image(client):
    server._current_image = server._CanvasImage(PNG, "image/png")
    resp = await client.get("/state", headers=TOKEN_HEADER)
    assert (await resp.json())["has_image"] is True


# ---------------------------------------------------------------------------
# call_tool with image_path
# ---------------------------------------------------------------------------

async def test_both_tools_accept_image_path():
    for tool in await server.list_tools():
        assert "image_path" in tool.inputSchema["properties"]
        assert "image_path" not in tool.inputSchema.get("required", [])


@pytest.mark.parametrize("name", ["open_canvas", "describe_sketch"])
async def test_image_is_available_during_the_call_and_cleared_on_submit(
    client, opened, png_file, name
):
    task = await _start_call(name, {"image_path": str(png_file)})

    state = await (await client.get("/state", headers=TOKEN_HEADER)).json()
    assert state["has_image"] is True
    image = await client.get("/image", headers=TOKEN_HEADER)
    assert await image.read() == PNG

    resp = await client.post("/submit", headers=TOKEN_HEADER, json={"image": VALID_PNG_B64})
    assert resp.status == 200
    result = await task
    assert isinstance(result[0], types.ImageContent)
    assert result[0].data == VALID_PNG_B64

    _assert_idle()
    assert (await client.get("/image", headers=TOKEN_HEADER)).status == 404


async def test_image_is_cleared_on_cancel(client, opened, png_file):
    task = await _start_call("open_canvas", {"image_path": str(png_file)})
    await client.post("/cancel", headers=TOKEN_HEADER)
    result = await task
    assert "closed the canvas" in result[0].text
    _assert_idle()


async def test_image_is_cleared_when_the_call_is_cancelled(opened, png_file):
    task = await _start_call("open_canvas", {"image_path": str(png_file)})
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    _assert_idle()


async def test_image_is_cleared_when_the_browser_fails_to_open(opened, png_file, monkeypatch):
    def fail(url):
        raise OSError("no browser")

    monkeypatch.setattr(server.webbrowser, "open", fail)
    with pytest.raises(OSError, match="no browser"):
        await server.call_tool("open_canvas", {"image_path": str(png_file)})
    _assert_idle()


async def test_bad_image_fails_before_the_browser_opens_and_frees_the_session(opened, tmp_path):
    with pytest.raises(ValueError, match="does not exist"):
        await server.call_tool("open_canvas", {"image_path": str(tmp_path / "nope.png")})
    assert opened == []
    assert server._current_call_id == ""
    _assert_idle()

    task = await _start_call("open_canvas", {})
    server._pending_future.set_result(VALID_PNG_B64)
    assert (await task)[0].data == VALID_PNG_B64


async def test_simultaneous_calls_only_let_one_in(opened, png_file):
    arguments = {"image_path": str(png_file)}
    first = asyncio.create_task(server.call_tool("open_canvas", arguments))
    second = asyncio.create_task(server.call_tool("open_canvas", arguments))
    with pytest.raises(RuntimeError, match="already open"):
        await second
    assert server._session_active is True  # the loser must not release the winner

    while server._pending_future is None:
        await asyncio.sleep(0.001)
    server._pending_future.set_result(VALID_PNG_B64)
    assert (await first)[0].data == VALID_PNG_B64


async def test_no_image_without_image_path(client, opened):
    task = await _start_call("describe_sketch", {"hint": "draw a cat"})
    state = await (await client.get("/state", headers=TOKEN_HEADER)).json()
    assert state["has_image"] is False
    assert state["hint"] == "draw a cat"
    server._pending_future.set_result(VALID_PNG_B64)
    result = await task
    assert result[1].text.startswith("The user has submitted a sketch. ")
