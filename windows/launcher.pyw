"""SlideMate for Windows: what the Start menu shortcut runs (with the bundled pythonw.exe, so no console).

The Mac app is a native window around the local server. On Windows the window is Microsoft Edge (or Chrome) in
app mode: no tabs or address bar, its own profile in %APPDATA%\\SlideMate\\browser, so it remembers SlideMate's
microphone permission and window size and is separate from your own browsing.

  1. If SlideMate's server is already running, just open another window (or the PDF passed in) and quit.
  2. Otherwise start server\\server.py (logging to %APPDATA%\\SlideMate\\server.log), wait until it answers, open the
     window, and stay running until the last SlideMate window closes. Then stop the server. The server also watches
     this process (SLIDEMATE_PARENT_PID), so it quits if the launcher is killed.
  3. Once a day, check GitHub for a newer release and offer to install it.

  launcher.pyw [file.pdf]       open SlideMate (with that PDF)
  launcher.pyw --server-only    start the server and exit once it answers (used by the installer's tests)
  launcher.pyw --info           print what it would use, as JSON
"""
import ctypes
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

APP = Path(__file__).resolve().parent              # the install folder: launcher.pyw, python\, server\, VERSION
SERVER = APP / "server" / "server.py"
PORT = int(os.environ.get("SLIDEMATE_PORT") or 8767)
BASE = f"http://127.0.0.1:{PORT}/"
DATA = Path(os.environ.get("SLIDEMATE_DATA") or Path(os.environ.get("APPDATA") or Path.home()) / "SlideMate")
PROFILE = DATA / "browser"
RELEASES = "https://api.github.com/repos/Mattlo0546/slidemate/releases/latest"
NO_WINDOW, DETACHED = 0x08000000, 0x00000008
IS_WIN = os.name == "nt"


def version():
    try:
        return (APP / "VERSION").read_text(encoding="utf-8").strip()
    except OSError:
        return "0"


def message(text, title="SlideMate", flags=0x40):  # MB_ICONINFORMATION
    if IS_WIN:
        return ctypes.windll.user32.MessageBoxW(None, text, title, flags | 0x10000)  # MB_SETFOREGROUND
    print(f"{title}: {text}")
    return 1


# ------------------------------------------------------------------ server


def healthy(timeout=1.0):
    try:
        with urllib.request.urlopen(BASE + "api/health", timeout=timeout) as r:
            return json.loads(r.read()).get("app") == "slidemate"
    except Exception:
        return False


def python_exe(console=False):
    """The bundled Python (pythonw.exe has no console window)."""
    for name in (["python.exe"] if console else ["pythonw.exe", "python.exe"]):
        p = APP / "python" / name
        if p.exists():
            return str(p)
    exe = Path(sys.executable)
    w = exe.with_name("pythonw.exe")
    return str(w if w.exists() and not console else exe)


def start_server(watch=True):
    DATA.mkdir(parents=True, exist_ok=True)
    log = open(DATA / "server.log", "ab")
    if (DATA / "server.log").stat().st_size > 5_000_000:  # keep it small: start over
        log.close()
        log = open(DATA / "server.log", "wb")
    log.write(f"\n--- SlideMate {version()} starting {time.strftime('%Y-%m-%d %H:%M:%S')} ---\n".encode())
    log.flush()
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1",
           "SLIDEMATE_VERSION": version()}
    if watch:  # the server quits when this launcher goes (killed, or the machine logs off)
        env["SLIDEMATE_PARENT_PID"] = str(os.getpid())
    env.pop("PYTHONHOME", None)
    env.pop("PYTHONPATH", None)
    kw = {"creationflags": NO_WINDOW} if IS_WIN else {}
    try:
        return subprocess.Popen([python_exe(), "-X", "utf8", str(SERVER)], cwd=str(SERVER.parent), env=env,
                                stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, **kw)
    finally:
        log.close()


def ensure_server(timeout=45, watch=True):
    """(ok, proc): proc is None when another SlideMate already runs the server."""
    if healthy():
        return True, None
    proc = start_server(watch)
    t0 = time.time()
    while time.time() - t0 < timeout:
        if healthy():
            return True, proc
        if proc.poll() is not None:
            return healthy(), None
        time.sleep(0.3)
    return False, proc


def log_tail(n=12):
    try:
        lines = (DATA / "server.log").read_text(encoding="utf-8", errors="replace").strip().splitlines()
        return "\n".join(lines[-n:])
    except OSError:
        return ""


# ------------------------------------------------------------------ window


def _app_path(exe):
    """Where Windows itself finds msedge.exe / chrome.exe (HKCU/HKLM App Paths)."""
    import winreg
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, rf"Software\Microsoft\Windows\CurrentVersion\App Paths\{exe}") as k:
                p = winreg.QueryValue(k, None)
                if p and Path(p.strip('"')).exists():
                    return p.strip('"')
        except OSError:
            continue
    return None


def browser():
    """Edge (every Windows 10/11 has it), else Chrome, else None (the default browser)."""
    if not IS_WIN:
        return None
    env = os.environ.get
    for exe, rel in (("msedge.exe", r"Microsoft\Edge\Application\msedge.exe"),
                     ("chrome.exe", r"Google\Chrome\Application\chrome.exe")):
        p = _app_path(exe)
        if p:
            return p
        for base in (env("ProgramFiles(x86)"), env("ProgramFiles"), env("LOCALAPPDATA")):
            if base and Path(base, rel).exists():
                return str(Path(base, rel))
    return None


def url_for(pdf=None):
    if not pdf:
        return BASE
    return BASE + "?file=" + urllib.parse.quote(str(Path(pdf).resolve()), safe="")


def open_window(pdf=None):
    """Open a SlideMate window. Returns the browser process, or None if it went to the default browser."""
    exe = browser()
    url = url_for(pdf)
    if not exe:
        os.startfile(url) if IS_WIN else print(url)  # noqa: S606
        return None
    PROFILE.mkdir(parents=True, exist_ok=True)
    return subprocess.Popen([exe, f"--app={url}", f"--user-data-dir={PROFILE}", "--no-first-run",
                             "--no-default-browser-check", "--disable-sync", "--window-size=1440,900",
                             "--disable-features=msEdgeSidebarV2,msHubApps,Translate,msUndersideButton"])


def profile_in_use():
    """Is any SlideMate window open? Chromium keeps <profile>\\lockfile open (so undeletable) while it runs."""
    lock = PROFILE / "lockfile"
    if not lock.exists():
        return False
    try:
        lock.unlink()
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def wait_for_windows_closed(proc):
    if proc is not None:
        proc.wait()  # the first window (a second launch hands its window to this same browser and exits)
    time.sleep(2)
    while profile_in_use():
        time.sleep(2)


def recording_now():
    """Is a lecture being recorded? (Never stop the server under a recording.)"""
    try:
        req = urllib.request.Request(BASE + "api/lectures/active", headers={"X-SlideMate": "1"})
        with urllib.request.urlopen(req, timeout=3) as r:
            return bool(json.loads(r.read()).get("recording"))
    except Exception:
        return False


# ------------------------------------------------------------------ updates


def newer(a, b):
    def parts(v):
        return [int(x) for x in v.lstrip("v").split(".") if x.isdigit()]
    return parts(a) > parts(b)


def check_for_updates(force=False):
    stamp = DATA / "update-check.json"
    try:
        last = json.loads(stamp.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        last = {}
    if not force and time.time() - last.get("at", 0) < 20 * 3600:
        return
    try:
        req = urllib.request.Request(RELEASES, headers={"Accept": "application/vnd.github+json",
                                                        "User-Agent": "SlideMate-Windows"})
        with urllib.request.urlopen(req, timeout=20) as r:
            rel = json.loads(r.read())
    except Exception:
        return
    stamp.write_text(json.dumps({"at": time.time()}), encoding="utf-8")
    latest = rel.get("tag_name", "").lstrip("v")
    asset = next((a for a in rel.get("assets", []) if a.get("name", "").endswith("-Windows-Setup.exe")), None)
    if not asset or not newer(latest, version()) or last.get("skipped") == latest:
        return
    notes = (rel.get("body") or "").split("### Install")[0].strip()
    notes = notes[:700] + ("…" if len(notes) > 700 else "")
    answer = message(f"SlideMate {latest} is available (you have {version()}).\n\n{notes}\n\n"
                     "Install it now? SlideMate closes and reopens.", "SlideMate update", 0x04 | 0x40)  # Yes/No
    if answer != 6:  # IDYES
        stamp.write_text(json.dumps({"at": time.time(), "skipped": latest}), encoding="utf-8")
        return
    if recording_now():
        message("A lecture is being recorded. SlideMate will offer the update again after you stop recording.")
        stamp.write_text(json.dumps({"at": 0}), encoding="utf-8")
        return
    setup = Path(tempfile.gettempdir()) / asset["name"]
    try:
        urllib.request.urlretrieve(asset["browser_download_url"], setup)
    except Exception as e:
        message(f"The download didn't finish ({e}). SlideMate will try again tomorrow.", flags=0x30)
        return
    # The installer closes SlideMate (Restart Manager), replaces it and, being silent, starts it again.
    subprocess.Popen([str(setup), "/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CLOSEAPPLICATIONS",
                      "/FORCECLOSEAPPLICATIONS"],
                     creationflags=DETACHED if IS_WIN else 0)
    close_everything()


def close_everything():
    """Close SlideMate's windows and server (for an update)."""
    if IS_WIN:
        prof, srv = (str(p).replace("'", "''") for p in (PROFILE, SERVER))
        script = ("Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -ne $PID -and ("
                  f"$_.CommandLine -like '*{prof}*' -or $_.CommandLine -like '*{srv}*') }} | "
                  "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }")
        subprocess.run(["powershell.exe", "-NoProfile", "-Command", script], creationflags=NO_WINDOW, timeout=30)
    os._exit(0)


# ------------------------------------------------------------------ main


def main(argv):
    pdf = next((a for a in argv if not a.startswith("--")), None)
    if "--info" in argv:
        print(json.dumps({"app": str(APP), "server": str(SERVER), "python": python_exe(), "data": str(DATA),
                          "browser": browser(), "url": url_for(pdf), "version": version(), "running": healthy()}))
        return 0
    ok, proc = ensure_server(watch="--server-only" not in argv)
    if "--server-only" in argv:
        if not ok:
            print(log_tail(), file=sys.stderr)
        return 0 if ok else 1
    if not ok:
        message("SlideMate couldn't start.\n\n" + (log_tail() or "No log yet.") +
                f"\n\nThe full log is in {DATA / 'server.log'}", flags=0x10)
        if proc:
            proc.kill()
        return 1
    window = open_window(pdf)
    if proc is None:
        return 0  # another SlideMate owns the server; this window joined it
    threading.Thread(target=check_for_updates, daemon=True).start()
    if window is None:  # opened in the default browser: nothing to watch, so leave the server running
        proc.wait()
        return 0
    wait_for_windows_closed(window)
    while recording_now():  # the window can't close mid-recording without asking; this is a last safety net
        time.sleep(10)
    proc.terminate()
    try:
        proc.wait(10)
    except subprocess.TimeoutExpired:
        proc.kill()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
