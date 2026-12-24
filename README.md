# sketchpad-mcp

<!-- mcp-name: io.github.kennycornellius-collab/sketchpad-mcp -->

[![CI](https://github.com/kennycornellius-collab/sketchpad-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/kennycornellius-collab/sketchpad-mcp/actions/workflows/ci.yml) [![PyPI](https://img.shields.io/pypi/v/sketchpad-mcp)](https://pypi.org/project/sketchpad-mcp/)

A visual input tool for AI coding agents. You sketch; the agent reads the sketch.

Most MCP drawing tools go **agent → human** (the agent generates a diagram for you to view). This one goes the other way: **human → agent**. Open a canvas, draw your idea, and the resulting image lands directly in the agent's context.

Or start from a screenshot: the agent opens it on the canvas, you circle what's wrong, and it fixes what you marked.

![A screenshot of a web page opens on the canvas, the misplaced button is circled, and Claude fixes it](https://raw.githubusercontent.com/kennycornellius-collab/sketchpad-mcp/main/docs/demo.gif)

---

## How it works

1. The agent calls `open_canvas` (or you ask it to: *"open the canvas, I want to sketch this"*)
2. A drawing tab opens in your default browser — powered by [Excalidraw](https://excalidraw.com/)
3. You sketch, paste, or annotate
4. Click **Send to Claude** — the PNG is returned directly to the agent
5. The tab stays open; the agent can call the tool again and your drawing is still there to refine

---

## Requirements

- Python 3.10+
- Claude Code (CLI)

---

## Installation

**Easiest — with [uv](https://docs.astral.sh/uv/) (no install step at all):**

```bash
claude mcp add sketchpad --transport stdio --scope user -- uvx sketchpad-mcp
```

`uvx` fetches the package from PyPI on first run and keeps it cached.

**Or with pip:**

```bash
pip install sketchpad-mcp
claude mcp add sketchpad --transport stdio --scope user -- sketchpad-mcp
```

If `sketchpad-mcp` isn't on your PATH (e.g. installed inside a venv), register the absolute path to the executable, or use `python -m sketchpad_mcp` with that environment's `python`.

**Verify it's registered:**

```bash
claude mcp list
```

You should see `sketchpad` in the list.

**From source (for development):**

```bash
git clone https://github.com/kennycornellius-collab/sketchpad-mcp.git
cd sketchpad-mcp
pip install -e ".[dev]"
pytest  # run the test suite
```

---

## Usage

Once registered, the tools are available in any Claude Code session.

**Let the agent decide** — Claude Code will open the canvas on its own when your description is ambiguous or visual.

**Ask explicitly:**

> "Open the canvas, I want to sketch the layout."

> "Draw me a rough wireframe and send it over."

The canvas tab stays alive across calls in the same session — you can refine the same drawing across multiple back-and-forths without losing your work.

**Mark up a screenshot** — give the agent an image file and ask to draw on it:

> "Open C:\shots\checkout.png on the canvas, I'll circle what's broken."

The image is locked in place so you can draw over it without moving it.

---

## Tools

### `open_canvas`

Opens the Excalidraw canvas and returns the sketch as a PNG image directly into the agent's context.

Use this when the agent can accept images (Claude Code always can).

**Optional parameters:**

- `hint` — a short reminder shown above the canvas (e.g. *"Sketch the dashboard layout"*).
- `image_path` — absolute path to a local image to mark up. See [Marking up an image](#marking-up-an-image).

### `describe_sketch`

Same canvas flow, but returns the PNG **plus a prompt asking the agent to describe what you drew** — the description is produced by the agent's own vision, no extra API key needed.

Use this when you want a reusable text representation of the sketch alongside the image — useful for saving the description to a file or passing it to a non-vision step later. Requires a vision-capable agent (Claude Code always is).

Takes the same optional `hint` and `image_path` parameters.

### Marking up an image

- **Formats:** PNG, JPEG, WebP, and GIF (first frame), up to 20 MB. The type is detected from the file's content, not its extension. SVG is not supported.
- **Paths:** must be absolute and local. Relative and network paths (`\\server\share`) are rejected.
- **Replaces the canvas:** opening an image replaces the current drawing. Press Ctrl+Z to get the old drawing back.

---

## Canvas controls

The canvas is a full Excalidraw instance — shapes, arrows, text, freehand, colors, undo/redo all work. A few things specific to sketchpad-mcp:

- **Send to Claude** — submits the current canvas state as a PNG, scaled down if needed to at most 2000 px on its longest side
- **Close tab** — closes the browser tab when you're done with the session. If the agent is waiting on a sketch, closing the tab (button or browser X) tells it immediately that you've declined, instead of leaving it waiting for the timeout

---

## License

MIT. See [LICENSE](LICENSE).

Built with assistance from [Claude Code](https://claude.ai/code). Excalidraw embedded via CDN under its [MIT license](https://github.com/excalidraw/excalidraw/blob/master/LICENSE).

---

## Other clients

sketchpad-mcp uses standard MCP stdio transport, so it should work with Cursor, Zed, Claude Desktop, and any other MCP-compatible coding agent. If you try it on one of those and want to help document the setup, feel free to open an issue or reach out — happy to add verified setup snippets for other clients.
