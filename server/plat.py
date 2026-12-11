"""What differs between macOS and Windows, in one place. Standard library only (pypdf is used on Windows if bundled).

Importing this on Windows also makes every subprocess start without a console window: the server runs under
pythonw.exe, and each CLI it starts (Claude, Codex, ffmpeg…) would otherwise flash a black window.
"""
import base64
import os
import re
import subprocess
import sys
import threading
import webbrowser
from pathlib import Path

IS_WIN = sys.platform.startswith("win")
IS_MAC = sys.platform == "darwin"
NAME = "windows" if IS_WIN else ("mac" if IS_MAC else "linux")
HOME = Path.home()
NO_WINDOW = 0x08000000 if IS_WIN else 0  # CREATE_NO_WINDOW
NEW_CONSOLE = 0x00000010 if IS_WIN else 0  # CREATE_NEW_CONSOLE


if IS_WIN:
    _popen_init = subprocess.Popen.__init__

    def _quiet_init(self, *args, **kw):
        flags = kw.get("creationflags", 0) or 0
        if not flags & (NEW_CONSOLE | 0x00000008):  # unless a visible console (or DETACHED_PROCESS) was asked for
            kw["creationflags"] = flags | NO_WINDOW
        _popen_init(self, *args, **kw)

    subprocess.Popen.__init__ = _quiet_init


# ------------------------------------------------------------------ places


def data_dir():
    """Where SlideMate keeps your chats, lecture notes and settings (never inside the app)."""
    if IS_WIN:
        return Path(os.environ.get("APPDATA") or HOME / "AppData" / "Roaming") / "SlideMate"
    return HOME / "Library" / "Application Support" / "SlideMate"


def extra_path(tools_bin):
    """Folders where the AI CLIs and tools usually install: apps started from the Dock/Start menu don't get the
    shell's PATH."""
    if not IS_WIN:
        return [str(tools_bin), str(HOME / ".local/bin"), str(HOME / ".grok/bin"), "/opt/homebrew/bin", "/usr/local/bin",
                str(HOME / ".npm-global/bin"), str(HOME / ".bun/bin"), "/usr/bin", "/bin", "/usr/sbin", "/sbin"]
    env = os.environ.get
    appdata = env("APPDATA") or str(HOME / "AppData" / "Roaming")
    local = env("LOCALAPPDATA") or str(HOME / "AppData" / "Local")
    return [str(tools_bin), str(HOME / ".local" / "bin"), os.path.join(appdata, "npm"),
            os.path.join(local, "Programs", "Ollama"), os.path.join(local, "Microsoft", "WinGet", "Links"),
            os.path.join(local, "cursor-agent"), str(HOME / ".grok" / "bin"), str(HOME / ".bun" / "bin"),
            os.path.join(env("ProgramData") or r"C:\ProgramData", "chocolatey", "bin"), str(HOME / "scoop" / "shims")]


def exe(path):
    """An executable's file name on this system (foo → foo.exe on Windows)."""
    p = Path(path)
    return p.with_name(p.name + ".exe") if IS_WIN and not p.suffix else p


def venv_bin(venv, name):
    return exe(Path(venv) / ("Scripts" if IS_WIN else "bin") / name)


def arch():
    """aarch64 or x86_64, for picking downloads (Apple Silicon reports x86_64 under Rosetta, so ask sysctl)."""
    if IS_MAC:
        try:
            if subprocess.run(["sysctl", "-n", "hw.optional.arm64"], capture_output=True, text=True).stdout.strip() == "1":
                return "aarch64"
        except Exception:
            pass
        return "x86_64"
    m = (os.environ.get("PROCESSOR_ARCHITEW6432") or os.environ.get("PROCESSOR_ARCHITECTURE") or "").upper() if IS_WIN \
        else os.uname().machine.lower()
    return "aarch64" if m in ("ARM64", "arm64", "aarch64") else "x86_64"


def target():
    """The Rust-style target triple downloads are named by (uv, Codex)."""
    return f"{arch()}-" + ("pc-windows-msvc" if IS_WIN else "apple-darwin")


def process_alive(pid):
    """Is this process still running? (os.kill(pid, 0) would *end* it on Windows.)"""
    if not IS_WIN:
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    import ctypes
    k32 = ctypes.windll.kernel32
    h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return False
    try:
        code = ctypes.c_ulong()
        return bool(k32.GetExitCodeProcess(h, ctypes.byref(code))) and code.value == 259  # STILL_ACTIVE
    finally:
        k32.CloseHandle(h)


def kill_tree(proc):
    """Stop a process and everything it started."""
    if proc is None or proc.poll() is not None:
        return
    try:
        if IS_WIN:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True, timeout=15)
        else:
            import signal
            os.killpg(proc.pid, signal.SIGTERM)
    except Exception:
        proc.terminate()


# ------------------------------------------------------------------ desktop


def reveal(path, open_dir=False):
    """Show a file in Finder / File Explorer (or open a folder, with open_dir)."""
    path = os.path.normpath(str(path))
    is_dir = os.path.isdir(path)
    if IS_WIN:
        if open_dir and is_dir:
            os.startfile(path)  # noqa: S606 - Windows only
        else:  # explorer wants /select,"<path>" as one raw argument
            subprocess.Popen(f'explorer /select,"{path}"')
    else:
        subprocess.run(["open", path] if open_dir and is_dir else ["open", "-R", path], timeout=15)


def open_folder(path):
    if IS_WIN:
        os.startfile(str(path))  # noqa: S606
    else:
        subprocess.run(["open", str(path)])


def open_url(url):
    if IS_WIN:
        try:
            os.startfile(url)  # noqa: S606 - the default browser, without a console
            return
        except OSError:
            pass
    elif IS_MAC:
        subprocess.Popen(["open", url])
        return
    webbrowser.open(url)


_PS_CLIPBOARD = ("Add-Type -AssemblyName System.Windows.Forms; Add-Type -AssemblyName System.Drawing; "
                 "$img = [System.Drawing.Image]::FromFile($env:SLIDEMATE_CLIP_PNG); "
                 "try { [System.Windows.Forms.Clipboard]::SetImage($img) } finally { $img.Dispose() }")


def powershell(script, env=None, timeout=60):
    """Run a PowerShell script (passed encoded, so there's no quoting to get wrong)."""
    enc = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    return subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-STA", "-ExecutionPolicy", "Bypass",
                           "-EncodedCommand", enc], env={**os.environ, **(env or {})}, timeout=timeout,
                          capture_output=True, text=True, stdin=subprocess.DEVNULL)


def copy_png(png_path):
    """Put a picture on the clipboard (on a Mac, Universal Clipboard then has it on the iPad too)."""
    try:
        if IS_WIN:
            return powershell(_PS_CLIPBOARD, {"SLIDEMATE_CLIP_PNG": os.path.abspath(png_path)}, 30).returncode == 0
        p = str(png_path).replace("\\", "\\\\").replace('"', '\\"')
        script = f'set the clipboard to (read (POSIX file "{p}") as «class PNGf»)'
        return subprocess.run(["osascript", "-e", script], timeout=15, capture_output=True).returncode == 0
    except Exception:
        return False


_TK_PICKER = r"""
import sys, tkinter
from tkinter import filedialog
root = tkinter.Tk(); root.withdraw(); root.attributes('-topmost', True)
p = filedialog.askdirectory(title=sys.argv[1], mustexist=True)
sys.stdout.write(p or '')
"""


def pick_folder(prompt="Choose the folder that holds your course folders"):
    """The system's folder picker. Returns a path or None."""
    if IS_WIN:
        py = Path(sys.executable)
        py = py.with_name("python.exe") if py.name.lower() == "pythonw.exe" and py.with_name("python.exe").exists() else py
        p = subprocess.run([str(py), "-c", _TK_PICKER, prompt], capture_output=True, text=True, timeout=600)
        out = p.stdout.strip()
        return os.path.normpath(out) if out else None
    script = f'POSIX path of (choose folder with prompt "{prompt}")'
    p = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=600)
    return p.stdout.strip().rstrip("/") or None


def move_to_trash(path):
    """Move a file or folder to the Trash / Recycle Bin. Returns (gone, error)."""
    if IS_WIN:
        script = ("Add-Type -AssemblyName Microsoft.VisualBasic; $p = $env:SLIDEMATE_TRASH; "
                  "if (Test-Path -LiteralPath $p -PathType Container) { "
                  "[Microsoft.VisualBasic.FileIO.FileSystem]::DeleteDirectory($p, 'OnlyErrorDialogs', 'SendToRecycleBin') } "
                  "else { [Microsoft.VisualBasic.FileIO.FileSystem]::DeleteFile($p, 'OnlyErrorDialogs', 'SendToRecycleBin') }")
        r = powershell(script, {"SLIDEMATE_TRASH": os.path.abspath(path)}, 60)
        return not Path(path).exists(), (r.stderr or "").strip()[:300]
    import json
    script = ('ObjC.import("Foundation");'
              f'var u=$.NSURL.fileURLWithPath({json.dumps(str(path))});'
              'var e=Ref();$.NSFileManager.defaultManager.trashItemAtURLResultingItemURLError(u,null,e);')
    r = subprocess.run(["osascript", "-l", "JavaScript", "-e", script], capture_output=True, text=True, timeout=30)
    return not Path(path).exists(), r.stderr.strip()


_PS_JPEG = """Add-Type -AssemblyName System.Drawing
$img = [System.Drawing.Image]::FromFile($env:SM_IN)
try {
  $max = [int]$env:SM_MAX; $s = [Math]::Min(1.0, $max / [Math]::Max($img.Width, $img.Height))
  $w = [Math]::Max(1, [int]($img.Width * $s)); $h = [Math]::Max(1, [int]($img.Height * $s))
  $bmp = New-Object System.Drawing.Bitmap $w, $h
  $g = [System.Drawing.Graphics]::FromImage($bmp)
  $g.InterpolationMode = 'HighQualityBicubic'; $g.Clear([System.Drawing.Color]::White); $g.DrawImage($img, 0, 0, $w, $h)
  $codec = [System.Drawing.Imaging.ImageCodecInfo]::GetImageEncoders() | Where-Object { $_.MimeType -eq 'image/jpeg' }
  $p = New-Object System.Drawing.Imaging.EncoderParameters 1
  $p.Param[0] = New-Object System.Drawing.Imaging.EncoderParameter ([System.Drawing.Imaging.Encoder]::Quality), 85L
  $bmp.Save($env:SM_OUT, $codec, $p); $g.Dispose(); $bmp.Dispose()
} finally { $img.Dispose() }"""


def image_to_jpeg(src, out, max_side):
    """Convert any picture the system can read (HEIC from an iPhone, TIFF, …) to a JPEG with the longest side
    capped. Returns True if out was written."""
    src, out = str(src), str(out)
    if IS_WIN:
        powershell(_PS_JPEG, {"SM_IN": src, "SM_OUT": out, "SM_MAX": str(max_side)}, 60)
        return Path(out).exists()
    info = subprocess.run(["sips", "-g", "pixelWidth", "-g", "pixelHeight", src],
                          capture_output=True, text=True, timeout=30).stdout
    dims = [int(x) for x in re.findall(r"pixel(?:Width|Height):\s*(\d+)", info)]
    if not dims:
        return False
    cmd = ["sips", "-s", "format", "jpeg", "-s", "formatOptions", "85"]
    if max(dims) > max_side:
        cmd += ["-Z", str(max_side)]
    subprocess.run(cmd + [src, "--out", out], capture_output=True, timeout=60)
    return Path(out).exists()


class _NoAwake:
    def terminate(self):
        pass


class _WinAwake:
    """Keeps Windows from sleeping (the screen may still turn off) until terminate()."""

    def __init__(self):
        self._stop = threading.Event()
        threading.Thread(target=self._hold, daemon=True).start()  # the request is per thread: hold it on one

    def _hold(self):
        try:
            import ctypes
            k32 = ctypes.windll.kernel32
            k32.SetThreadExecutionState(0x80000000 | 0x00000001)  # ES_CONTINUOUS | ES_SYSTEM_REQUIRED
            self._stop.wait()
            k32.SetThreadExecutionState(0x80000000)
        except Exception:
            pass

    def terminate(self):
        self._stop.set()


def keep_awake():
    """Stop the computer sleeping (lid open, screen may dim) until .terminate() is called."""
    if IS_WIN:
        return _WinAwake()
    try:
        return subprocess.Popen(["caffeinate", "-i", "-s"])
    except OSError:
        return _NoAwake()


def claude_desktop_config():
    if IS_WIN:
        return Path(os.environ.get("APPDATA") or HOME / "AppData" / "Roaming") / "Claude" / "claude_desktop_config.json"
    return HOME / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"


def chrome_installed():
    if IS_WIN:
        for base in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)"), os.environ.get("LOCALAPPDATA")):
            if base and Path(base, "Google", "Chrome", "Application", "chrome.exe").exists():
                return True
        return False
    return Path("/Applications/Google Chrome.app").exists()


def playwright_cache():
    if IS_WIN:
        return Path(os.environ.get("LOCALAPPDATA") or HOME / "AppData" / "Local") / "ms-playwright"
    return HOME / "Library" / "Caches" / "ms-playwright"


# ------------------------------------------------------------------ PDFs
# poppler's pdftotext/pdfinfo when installed; on Windows otherwise pypdf (bundled with the Windows app).


def _pypdf(path):
    try:
        import pypdf  # noqa: F401
    except ImportError:
        return None
    try:
        return pypdf.PdfReader(str(path))
    except Exception:
        return None


def pdf_tools(which):
    """Can SlideMate read text out of PDFs here?"""
    if which("pdftotext"):
        return True
    try:
        import pypdf  # noqa: F401
        return True
    except ImportError:
        return False


def pdf_page_count(path, which):
    tool = which("pdfinfo")
    if tool:
        try:
            out = subprocess.run([tool, str(path)], capture_output=True, text=True, timeout=20).stdout
            m = re.search(r"^Pages:\s+(\d+)", out, re.M)
            if m:
                return int(m.group(1))
        except (OSError, subprocess.SubprocessError):
            pass
    r = _pypdf(path)
    try:
        return len(r.pages) if r is not None else 0
    except Exception:
        return 0


def pdf_text(path, which, layout=True, last_page=None):
    """Text of a PDF, pages separated by form feeds (\\f), like pdftotext. "" if it can't be read."""
    tool = which("pdftotext")
    if tool:
        cmd = [tool, "-q"] + (["-layout"] if layout else []) + (["-l", str(last_page)] if last_page else [])
        try:
            out = subprocess.run(cmd + [str(path), "-"], capture_output=True, text=True, encoding="utf-8",
                                 errors="replace", timeout=120).stdout
            if out.strip():
                return out
        except (OSError, subprocess.SubprocessError):
            pass
    r = _pypdf(path)
    if r is None:
        return ""
    out = []
    try:
        for page in r.pages[:last_page] if last_page else r.pages:
            try:
                t = page.extract_text(extraction_mode="layout") if layout else page.extract_text()
            except Exception:
                try:
                    t = page.extract_text()
                except Exception:
                    t = ""
            out.append((t or "") + "\f")
    except Exception:
        pass
    return "".join(out)
