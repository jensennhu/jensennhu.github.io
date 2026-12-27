#!/usr/bin/env python3
"""
editor.py — Browser-based editor for the portfolio site

Usage:
    python editor.py

Opens http://localhost:5500, which shows the rendered site next to its source
(UI in editor_ui/site.html):
  - Click any part of the site to jump to the source behind it
  - Follow links on the site to open other pages and posts
  - Save re-renders the site with Quarto; Publish commits and pushes

http://localhost:5500/new writes a new post, with:
  - Split-pane markdown editor + live preview
  - Drag & drop images (auto-saved to images/)
  - Publish button (writes a chapters/*.qmd file, registers it in
    _quarto.yml and index.qmd, then commits and pushes to GitHub)
"""

import os
import sys
import json
import base64
import glob
import hashlib
import mimetypes
import subprocess
import threading
import webbrowser
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import parse_qs, unquote, urlparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from publish import (
    REPO_ROOT, CHAPTERS_DIR, IMAGES_DIR, INDEX_FILE, QUARTO_CONFIG, SITE_URL,
    slugify, get_categories, update_quarto_chapters, update_index,
)

PORT = 5500

BOOK_DIR     = os.path.join(REPO_ROOT, "_book")
SITE_UI_FILE = os.path.join(REPO_ROOT, "editor_ui", "site.html")

# Held while Quarto rewrites _book, so pages are never served half-built.
RENDER_LOCK = threading.Lock()


# ---------------------------------------------------------------------------
# Site source files
# ---------------------------------------------------------------------------

def editable_files():
    """Repo-relative paths the site editor may read and write."""
    chapters = sorted(glob.glob(os.path.join(CHAPTERS_DIR, "*.qmd")))
    paths = ["index.qmd"] + [f"chapters/{os.path.basename(c)}" for c in chapters]
    paths += ["404.qmd", "_quarto.yml", "custom.scss"]
    return [p for p in paths if os.path.isfile(os.path.join(REPO_ROOT, p))]


def read_source(path):
    """Return (text, hash) for an editable file."""
    with open(os.path.join(REPO_ROOT, path), "rb") as f:
        data = f.read()
    return data.decode("utf-8"), hashlib.sha256(data).hexdigest()


def site_is_stale():
    """True if any source file is newer than the last render."""
    built = os.path.join(BOOK_DIR, "index.html")
    if not os.path.isfile(built):
        return True
    built_at = os.path.getmtime(built)
    return any(os.path.getmtime(os.path.join(REPO_ROOT, p)) > built_at for p in editable_files())


def render_site():
    """Render the whole book. Returns an error message, or None on success."""
    with RENDER_LOCK:
        try:
            result = subprocess.run(
                ["quarto", "render", "--to", "html", "--no-clean"], cwd=REPO_ROOT,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                env={**os.environ, "NO_COLOR": "1"},
            )
        except FileNotFoundError:
            return "Quarto is not installed or not on PATH"
    if result.returncode != 0:
        lines = result.stdout.strip().splitlines()
        first = next((i for i, l in enumerate(lines) if "ERROR" in l), max(0, len(lines) - 12))
        return "Quarto could not render the site:\n" + "\n".join(lines[first:first + 12])
    return None


def git(*args):
    return subprocess.run(["git", *args], cwd=REPO_ROOT, capture_output=True, text=True)


def pending_changes():
    """Site files that differ from the last commit."""
    out = git("status", "--porcelain", "-z", "--no-renames", "--untracked-files=all",
              "--", "chapters", "images", "index.qmd", "404.qmd", "_quarto.yml", "custom.scss")
    if out.returncode != 0:
        raise RuntimeError(out.stderr.strip())
    return [entry[3:] for entry in out.stdout.split("\0") if entry]


def unpushed_commits():
    out = git("rev-list", "--count", "@{upstream}..HEAD")
    return int(out.stdout) if out.returncode == 0 else 0


# ---------------------------------------------------------------------------
# HTML / CSS / JS — embedded single-page app
# ---------------------------------------------------------------------------

HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Portfolio Editor</title>
<style>
  *, *::before, *::after { box-sizing: border-box; margin: 0; padding: 0; }

  body {
    font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Helvetica, Arial, sans-serif;
    background: #f6f8fa;
    height: 100vh;
    display: flex;
    flex-direction: column;
    overflow: hidden;
  }

  /* ── Header ── */
  header {
    background: #24292f;
    color: #e6edf3;
    padding: 10px 18px;
    display: flex;
    align-items: center;
    gap: 10px;
    flex-shrink: 0;
  }
  header svg { flex-shrink: 0; }
  header h1 { font-size: 15px; font-weight: 600; letter-spacing: 0.2px; }

  /* ── Toolbar ── */
  .toolbar {
    background: #ffffff;
    border-bottom: 1px solid #d0d7de;
    padding: 9px 16px;
    display: flex;
    align-items: center;
    gap: 10px;
    flex-shrink: 0;
    flex-wrap: wrap;
  }
  .toolbar label {
    font-size: 12px;
    font-weight: 600;
    color: #57606a;
    text-transform: uppercase;
    letter-spacing: 0.4px;
    white-space: nowrap;
  }
  .toolbar input[type="text"],
  .toolbar select {
    padding: 5px 10px;
    border: 1px solid #d0d7de;
    border-radius: 6px;
    font-size: 13px;
    color: #24292f;
    background: #f6f8fa;
    outline: none;
    transition: border-color 0.15s, box-shadow 0.15s;
  }
  .toolbar input[type="text"]:focus,
  .toolbar select:focus {
    border-color: #0969da;
    box-shadow: 0 0 0 3px rgba(9,105,218,0.15);
    background: #fff;
  }
  #title-input { flex: 1; min-width: 200px; max-width: 420px; }

  .spacer { flex: 1; }

  .publish-btn {
    background: #1a7f37;
    color: #fff;
    border: none;
    padding: 6px 18px;
    border-radius: 6px;
    font-size: 13px;
    font-weight: 600;
    cursor: pointer;
    transition: background 0.15s;
    white-space: nowrap;
  }
  .publish-btn:hover:not(:disabled) { background: #156d30; }
  .publish-btn:disabled { background: #7cc896; cursor: not-allowed; }

  /* ── Panes ── */
  .panes {
    flex: 1;
    display: flex;
    overflow: hidden;
    min-height: 0;
  }

  .pane {
    flex: 1;
    display: flex;
    flex-direction: column;
    overflow: hidden;
    min-width: 0;
  }
  .pane + .pane { border-left: 1px solid #d0d7de; }

  .pane-label {
    padding: 5px 14px;
    font-size: 11px;
    font-weight: 600;
    color: #57606a;
    text-transform: uppercase;
    letter-spacing: 0.5px;
    background: #f6f8fa;
    border-bottom: 1px solid #d0d7de;
    flex-shrink: 0;
  }

  #editor {
    flex: 1;
    border: none;
    outline: none;
    padding: 16px;
    font-family: 'SFMono-Regular', 'Cascadia Code', Consolas, 'Liberation Mono', monospace;
    font-size: 13.5px;
    line-height: 1.65;
    resize: none;
    color: #24292f;
    background: #fff;
    tab-size: 2;
  }

  /* ── Preview typography ── */
  #preview {
    flex: 1;
    overflow-y: auto;
    padding: 18px 24px;
    background: #fff;
    font-size: 15px;
    line-height: 1.75;
    color: #24292f;
  }
  #preview img { max-width: 100%; border-radius: 6px; display: block; margin: 12px 0; }
  #preview h1, #preview h2 { border-bottom: 1px solid #d0d7de; padding-bottom: 6px; margin: 1.4em 0 0.6em; }
  #preview h3, #preview h4 { margin: 1.2em 0 0.4em; }
  #preview p { margin: 0.75em 0; }
  #preview ul, #preview ol { padding-left: 2em; margin: 0.5em 0; }
  #preview li { margin: 0.25em 0; }
  #preview a { color: #0969da; }
  #preview code {
    background: #f6f8fa;
    border: 1px solid #d0d7de;
    border-radius: 4px;
    padding: 1px 5px;
    font-size: 12.5px;
    font-family: 'SFMono-Regular', Consolas, monospace;
  }
  #preview pre {
    background: #f6f8fa;
    border: 1px solid #d0d7de;
    border-radius: 6px;
    padding: 14px 16px;
    overflow-x: auto;
    margin: 0.8em 0;
  }
  #preview pre code { background: none; border: none; padding: 0; }
  #preview blockquote {
    border-left: 3px solid #d0d7de;
    padding-left: 16px;
    color: #57606a;
    margin: 0.8em 0;
  }
  #preview strong { font-weight: 600; }
  #preview hr { border: none; border-top: 1px solid #d0d7de; margin: 1.5em 0; }
  #preview table { border-collapse: collapse; width: 100%; margin: 0.8em 0; }
  #preview th, #preview td { border: 1px solid #d0d7de; padding: 6px 12px; }
  #preview th { background: #f6f8fa; font-weight: 600; }

  /* ── Status bar ── */
  .statusbar {
    background: #24292f;
    color: #8b949e;
    padding: 4px 14px;
    font-size: 12px;
    display: flex;
    align-items: center;
    gap: 7px;
    flex-shrink: 0;
  }
  .status-dot {
    width: 7px; height: 7px;
    border-radius: 50%;
    background: #3fb950;
    flex-shrink: 0;
    transition: background 0.2s;
  }
  .statusbar.busy .status-dot { background: #e3b341; }
  .statusbar.error .status-dot { background: #f85149; }
  .statusbar.success .status-dot { background: #3fb950; }
  #status-text { transition: color 0.2s; }
  .statusbar.error #status-text { color: #ffa198; }
  .statusbar.success #status-text { color: #56d364; }

  /* ── Drag overlay ── */
  #drag-overlay {
    display: none;
    position: fixed;
    inset: 0;
    background: rgba(9, 105, 218, 0.07);
    border: 3px dashed #0969da;
    z-index: 200;
    align-items: center;
    justify-content: center;
    flex-direction: column;
    gap: 12px;
    pointer-events: none;
  }
  #drag-overlay.active { display: flex; }
  #drag-overlay span {
    font-size: 22px;
    font-weight: 700;
    color: #0969da;
    letter-spacing: -0.3px;
  }
  #drag-overlay small {
    font-size: 13px;
    color: #57606a;
  }
</style>
</head>
<body>

<header>
  <svg width="20" height="20" viewBox="0 0 16 16" fill="#e6edf3">
    <path d="M14 4.5V14a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V2a2 2 0 0 1 2-2h5.5L14 4.5zM9.5 3A1.5 1.5 0 0 1 8 1.5v-1H4a1 1 0 0 0-1 1v12a1 1 0 0 0 1 1h8a1 1 0 0 0 1-1V4H9.5V3z"/>
  </svg>
  <h1>New Post</h1>
  <a href="/" style="margin-left:auto;color:#e6edf3;font-size:13px">← Back to site editor</a>
</header>

<div class="toolbar">
  <label for="title-input">Title</label>
  <input type="text" id="title-input" placeholder="Post title…" autocomplete="off" />

  <label for="subtitle-input">Subtitle</label>
  <input type="text" id="subtitle-input" placeholder="Card subtitle…" autocomplete="off" style="max-width:200px" />

  <label for="category-select">Category</label>
  <select id="category-select">
    <option value="">Loading…</option>
  </select>

  <label for="cover-image-select">Cover</label>
  <select id="cover-image-select">
    <option value="">None</option>
  </select>

  <label for="date-input">Date</label>
  <input type="date" id="date-input" />

  <div class="spacer"></div>
  <button class="publish-btn" id="publish-btn" onclick="publish()">Publish →</button>
</div>

<div class="panes">
  <div class="pane">
    <div class="pane-label">Markdown — drop images anywhere</div>
    <textarea id="editor" spellcheck="true" placeholder="Write your post in Markdown…&#10;&#10;Drop images onto this page to upload and insert them."></textarea>
  </div>
  <div class="pane">
    <div class="pane-label">Preview</div>
    <div id="preview"></div>
  </div>
</div>

<div class="statusbar" id="statusbar">
  <div class="status-dot"></div>
  <span id="status-text">Ready — drop images anywhere to upload</span>
</div>

<div id="drag-overlay">
  <span>Drop to upload image</span>
  <small>Image will be saved to images/ and inserted at cursor</small>
</div>

<script src="https://cdn.jsdelivr.net/npm/marked@9/marked.min.js"></script>
<script>
// ── Marked setup ────────────────────────────────────────────────────────────
marked.setOptions({ breaks: true, gfm: true });

// ── Elements ────────────────────────────────────────────────────────────────
const editor   = document.getElementById('editor');
const preview  = document.getElementById('preview');
const statusEl = document.getElementById('statusbar');
const statusTx = document.getElementById('status-text');
const overlay  = document.getElementById('drag-overlay');
const catSel   = document.getElementById('category-select');

// ── Live preview ─────────────────────────────────────────────────────────────
editor.addEventListener('input', updatePreview);
function updatePreview() {
  preview.innerHTML = marked.parse(editor.value || '');
}

// ── Status bar ───────────────────────────────────────────────────────────────
function setStatus(msg, state = 'idle') {
  // state: 'idle' | 'busy' | 'error' | 'success'
  statusEl.className = 'statusbar ' + state;
  statusTx.textContent = msg;
}

// ── Categories ───────────────────────────────────────────────────────────────
async function loadCategories() {
  try {
    const cats = await fetch('/categories').then(r => r.json());
    catSel.innerHTML = '';
    cats.forEach(cat => {
      const o = document.createElement('option');
      o.value = cat; o.textContent = cat;
      catSel.appendChild(o);
    });
    const newOpt = document.createElement('option');
    newOpt.value = '__new__'; newOpt.textContent = '＋ New category';
    catSel.appendChild(newOpt);
  } catch {
    setStatus('Could not load categories — is the server running?', 'error');
  }
}

catSel.addEventListener('change', () => {
  if (catSel.value !== '__new__') return;
  const name = prompt('Enter new category name:');
  if (name && name.trim()) {
    const opt = document.createElement('option');
    opt.value = name.trim();
    opt.textContent = name.trim();
    catSel.insertBefore(opt, catSel.querySelector('option[value="__new__"]'));
    catSel.value = name.trim();
  } else {
    catSel.selectedIndex = 0;
  }
});

// ── Drag & drop ───────────────────────────────────────────────────────────────
let dragDepth = 0;

document.addEventListener('dragenter', e => {
  if ([...e.dataTransfer.types].includes('Files')) {
    dragDepth++;
    overlay.classList.add('active');
  }
});
document.addEventListener('dragleave', () => {
  if (--dragDepth <= 0) { dragDepth = 0; overlay.classList.remove('active'); }
});
document.addEventListener('dragover', e => e.preventDefault());
document.addEventListener('drop', async e => {
  e.preventDefault();
  dragDepth = 0;
  overlay.classList.remove('active');
  const images = [...e.dataTransfer.files].filter(f => f.type.startsWith('image/'));
  if (!images.length) { setStatus('Drop ignored — only image files are supported', 'error'); return; }
  for (const img of images) await uploadImage(img);
});

// ── Image upload ──────────────────────────────────────────────────────────────
async function uploadImage(file) {
  setStatus(`Uploading ${file.name}…`, 'busy');
  const b64 = await new Promise(res => {
    const r = new FileReader();
    r.onload = () => res(r.result.split(',')[1]);
    r.readAsDataURL(file);
  });
  try {
    const data = await fetch('/upload-image', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ filename: file.name, data: b64 }),
    }).then(r => r.json());
    if (data.error) { setStatus(`Upload failed: ${data.error}`, 'error'); return; }
    insertAtCursor('\n' + data.markdown + '\n');
    uploadedImages.push(data.filename);
    refreshCoverSelect();
    setStatus(`Uploaded ${data.filename} — inserted into editor`, 'success');
  } catch (err) {
    setStatus(`Upload error: ${err.message}`, 'error');
  }
}

function insertAtCursor(text) {
  const s = editor.selectionStart, e2 = editor.selectionEnd;
  editor.value = editor.value.slice(0, s) + text + editor.value.slice(e2);
  editor.selectionStart = editor.selectionEnd = s + text.length;
  editor.focus();
  updatePreview();
}

// ── Cover image select ────────────────────────────────────────────────────────
const uploadedImages = [];

function refreshCoverSelect() {
  const sel = document.getElementById('cover-image-select');
  sel.innerHTML = '<option value="">None</option>';
  uploadedImages.forEach(f => {
    const o = document.createElement('option');
    o.value = f; o.textContent = f;
    sel.appendChild(o);
  });
  if (uploadedImages.length) sel.value = uploadedImages[uploadedImages.length - 1];
}

// ── Publish ───────────────────────────────────────────────────────────────────
async function publish() {
  const title       = document.getElementById('title-input').value.trim();
  const subtitle    = document.getElementById('subtitle-input').value.trim();
  const category    = catSel.value;
  const cover_image = document.getElementById('cover-image-select').value;
  const date        = document.getElementById('date-input').value;
  const content     = editor.value.trim();

  if (!title)    { setStatus('Title is required before publishing', 'error'); return; }
  if (!category) { setStatus('Category is required before publishing', 'error'); return; }
  if (!content)  { setStatus('Post content is empty', 'error'); return; }

  const btn = document.getElementById('publish-btn');
  btn.disabled = true;
  setStatus('Publishing… committing and pushing to GitHub', 'busy');

  try {
    const res = await fetch('/publish', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ title, subtitle, category, cover_image, date, content }),
    }).then(r => r.json());

    if (res.error) {
      setStatus(`Publish failed: ${res.error}`, 'error');
    } else {
      setStatus(`Published! Live at: ${res.url}  (GitHub Actions takes ~1 min to build)`, 'success');
    }
  } catch (err) {
    setStatus(`Network error: ${err.message}`, 'error');
  } finally {
    btn.disabled = false;
  }
}

// ── Init ─────────────────────────────────────────────────────────────────────
document.getElementById('date-input').value = new Date().toISOString().slice(0, 10);
loadCategories();
updatePreview();
</script>
</body>
</html>
"""


# ---------------------------------------------------------------------------
# HTTP request handler
# ---------------------------------------------------------------------------

class Handler(BaseHTTPRequestHandler):

    def do_GET(self):
        if not self._is_local():
            return
        url  = urlparse(self.path)
        path = unquote(url.path)
        if path == '/':
            with open(SITE_UI_FILE, 'rb') as f:
                self._send(f.read(), 'text/html; charset=utf-8')
        elif path == '/new':
            self._html()
        elif path == '/categories':
            self._json(get_categories())
        elif path == '/api/state':
            self._json({'files': editable_files(), 'stale': site_is_stale()})
        elif path == '/api/file':
            self._read_file(parse_qs(url.query).get('path', [''])[0])
        elif path == '/api/changes':
            self._changes()
        elif path.startswith('/site/'):
            self._site_file(path[len('/site/'):])
        elif path.startswith('/images/'):
            self._image(path[len('/images/'):])
        else:
            self._site_file(path[1:])  # root-relative links inside the site

    def do_POST(self):
        if not self._is_local():
            return
        path = urlparse(self.path).path
        if path == '/upload-image':
            self._upload_image()
        elif path == '/publish':
            self._publish()
        elif path == '/api/save':
            self._save_file()
        elif path == '/api/render':
            self._body()
            error = render_site()
            self._json({'error': error} if error else {}, 500 if error else 200)
        elif path == '/api/publish':
            self._publish_changes()
        else:
            self._json({'error': 'Not found'}, 404)

    def _is_local(self):
        """Refuse requests other websites make to this server through the browser."""
        hosts = (f'localhost:{PORT}', f'127.0.0.1:{PORT}')
        origin = self.headers.get('Origin')
        if self.headers.get('Host') in hosts and (
                origin is None or origin in [f'http://{h}' for h in hosts]):
            return True
        self._json({'error': 'Forbidden'}, 403)
        return False

    # ── helpers ──────────────────────────────────────────────────────────────

    def _body(self):
        n = int(self.headers.get('Content-Length', 0))
        return json.loads(self.rfile.read(n))

    def _json(self, data, status=200):
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', len(body))
        self.end_headers()
        self.wfile.write(body)

    def _send(self, body, mime):
        self.send_response(200)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', len(body))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(body)

    def _html(self):
        self._send(HTML.encode(), 'text/html; charset=utf-8')

    # ── site editor ──────────────────────────────────────────────────────────

    def _site_file(self, rel):
        """Serve a file from the rendered site."""
        if not rel or rel.endswith('/'):
            rel += 'index.html'
        root = os.path.realpath(BOOK_DIR)
        full = os.path.realpath(os.path.join(root, rel))
        with RENDER_LOCK:
            found = full.startswith(root + os.sep) and os.path.isfile(full)
            if found:
                with open(full, 'rb') as f:
                    data = f.read()
        if not found:
            self._json({'error': 'Not found'}, 404); return
        self._send(data, mimetypes.guess_type(full)[0] or 'application/octet-stream')

    def _read_file(self, path):
        if path not in editable_files():
            self._json({'error': f'Not an editable file: {path}'}, 404); return
        text, digest = read_source(path)
        self._json({'text': text.replace('\r\n', '\n'), 'hash': digest})

    def _save_file(self):
        body = self._body()
        path, text = body['path'], body['text']
        if path not in editable_files():
            self._json({'error': f'Not an editable file: {path}'}, 404); return
        on_disk, digest = read_source(path)
        if digest != body['hash']:
            self._json({'error': f'{path} was changed outside this editor, so it was not saved. '
                                 'Copy your text, reload this page, and reapply it.'}, 409); return
        if '\r\n' in on_disk:
            text = text.replace('\n', '\r\n')
        with open(os.path.join(REPO_ROOT, path), 'wb') as f:
            f.write(text.encode('utf-8'))
        self._json({'hash': read_source(path)[1]})

    def _changes(self):
        try:
            files = pending_changes()
        except RuntimeError as e:
            self._json({'error': str(e)}, 500); return
        branch = git('branch', '--show-current').stdout.strip()
        self._json({'files': files, 'branch': branch, 'ahead': unpushed_commits()})

    def _publish_changes(self):
        body = self._body()
        files = body.get('files', [])
        message = body.get('message', '').strip() or 'Update site content'
        if not set(files) <= set(pending_changes()):
            self._json({'error': 'The changed files are different now. Open Publish again.'}, 409); return
        if not files and not unpushed_commits():
            self._json({'error': 'No files selected, nothing was published.'}, 400); return
        if files:
            for args in (['add', '--', *files], ['commit', '-m', message, '--', *files]):
                result = git(*args)
                if result.returncode != 0:
                    self._json({'error': f'git {args[0]} failed:\n{result.stderr or result.stdout}'}, 500); return
        result = git('push')
        if result.returncode != 0:
            self._json({'error': f'Committed locally, but the push failed:\n{result.stderr}'}, 500); return
        self._json({'url': SITE_URL})


    def _image(self, filename):
        img_path = os.path.join(IMAGES_DIR, os.path.basename(filename))
        if not os.path.isfile(img_path):
            self._json({'error': 'Not found'}, 404)
            return
        ext = os.path.splitext(filename)[1].lstrip('.').lower()
        mime = {
            'png': 'image/png', 'jpg': 'image/jpeg', 'jpeg': 'image/jpeg',
            'gif': 'image/gif', 'webp': 'image/webp', 'svg': 'image/svg+xml',
        }.get(ext, 'application/octet-stream')
        with open(img_path, 'rb') as f:
            data = f.read()
        self.send_response(200)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', len(data))
        self.end_headers()
        self.wfile.write(data)

    # ── POST /upload-image ────────────────────────────────────────────────────

    def _upload_image(self):
        body = self._body()
        filename = os.path.basename(body['filename'])
        data = base64.b64decode(body['data'])

        dest = os.path.join(IMAGES_DIR, filename)
        if os.path.exists(dest):
            base, ext = os.path.splitext(filename)
            i = 1
            while os.path.exists(dest):
                filename = f"{base}_{i}{ext}"
                dest = os.path.join(IMAGES_DIR, filename)
                i += 1

        with open(dest, 'wb') as f:
            f.write(data)

        alt = os.path.splitext(filename)[0]
        self._json({'filename': filename, 'markdown': f'![{alt}](/images/{filename})'})

    # ── POST /publish ─────────────────────────────────────────────────────────

    def _publish(self):
        body = self._body()
        title       = body.get('title', '').strip()
        content     = body.get('content', '').strip()
        category    = body.get('category', '').strip()
        subtitle    = body.get('subtitle', '').strip()
        cover_image = body.get('cover_image', '').strip()
        date_str    = body.get('date', '').strip()

        if not title:
            self._json({'error': 'Title is required'}, 400); return
        if not content:
            self._json({'error': 'Content is empty'}, 400); return
        if not category:
            self._json({'error': 'Category is required'}, 400); return

        from datetime import date as date_type
        try:
            chapter_date = date_type.fromisoformat(date_str) if date_str else date_type.today()
        except ValueError:
            chapter_date = date_type.today()

        slug         = slugify(title)
        filename     = f"{slug}.qmd"
        dest         = os.path.join(CHAPTERS_DIR, filename)
        chapter_path = f"chapters/{filename}"

        if os.path.exists(dest):
            self._json({'error': f'Chapter already exists: chapters/{filename}'}, 409); return

        full = f"---\ntitle: \"{title}\"\ndate: {chapter_date}\n---\n\n{content}\n"
        with open(dest, 'w') as f:
            f.write(full)

        update_quarto_chapters(chapter_path, category)
        update_index(title, chapter_path, category, subtitle, cover_image)

        url = f"{SITE_URL}/chapters/{slug}.html"
        try:
            subprocess.run(['git', 'add', dest, 'images/', QUARTO_CONFIG, INDEX_FILE], cwd=REPO_ROOT, check=True)
            subprocess.run(['git', 'commit', '-m', f'Add chapter: {title}'], cwd=REPO_ROOT, check=True)
            subprocess.run(['git', 'push'], cwd=REPO_ROOT, check=True)
        except subprocess.CalledProcessError as e:
            self._json({'error': str(e), 'url': url}, 500); return

        self._json({'url': url})

    def log_message(self, *_):
        pass  # suppress console noise


# ---------------------------------------------------------------------------

if __name__ == '__main__':
    server = ThreadingHTTPServer(('localhost', PORT), Handler)
    url = f'http://localhost:{PORT}'
    print(f'Site editor → {url}')
    print('Press Ctrl+C to stop.\n')
    webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print('\nStopped.')
