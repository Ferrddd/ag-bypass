"""Self-updater for Antigravity Bypass with interactive prompt and config preservation."""

import os
from pathlib import Path
import re
import shutil
import sys
import tarfile
import urllib.error
import urllib.request
import zipfile

from core import __version__

REPO_URL = "https://github.com/Ferrddd/ag-bypass"
_EXEC_MODES = {"ag", "install.sh", "uninstall.sh"}


def parse_version(ver: str) -> tuple[tuple[int, ...], int, tuple[tuple[int, object], ...]]:
    """Parse SemVer tag (e.g. 'v1.1.0-rc.1') into a comparable tuple."""
    clean = (ver or "").strip().lstrip("vV")
    core_part, _, pre_part = clean.partition("-")
    nums = tuple(int(x) for x in re.findall(r"\d+", core_part)) or (0,)
    if not pre_part:
        return nums, 1, ()
    pre_tokens = []
    for tok in re.split(r"[.-]+", pre_part):
        if not tok:
            continue
        if tok.isdigit():
            pre_tokens.append((0, int(tok)))
        else:
            pre_tokens.append((1, tok.lower()))
    return nums, 0, tuple(pre_tokens)


def is_newer_version(remote_tag: str, current_ver: str = __version__) -> bool:
    """Return True if remote_tag is a valid version strictly newer than current_ver."""
    tag = (remote_tag or "").strip()
    if not re.match(r"^v?\d+(?:\.\d+)+(?:[.-][0-9A-Za-z.-]+)?$", tag):
        return False
    return parse_version(tag) > parse_version(current_ver)


def fetch_latest_version(timeout: float = 2.5) -> str | None:
    """Return the latest stable GitHub Release tag without hitting rate-limited REST APIs."""
    req = urllib.request.Request(
        f"{REPO_URL}/releases/latest",
        method="HEAD",
        headers={"User-Agent": f"ag-bypass/{__version__}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            final_url = resp.geturl() or ""
    except urllib.error.HTTPError as e:
        if e.code == 405:
            req_get = urllib.request.Request(
                f"{REPO_URL}/releases/latest",
                headers={"User-Agent": f"ag-bypass/{__version__}"},
            )
            try:
                with urllib.request.urlopen(req_get, timeout=timeout) as resp:
                    final_url = resp.geturl() or ""
            except Exception:
                return None
        else:
            return None
    except Exception:
        return None

    tag = final_url.rstrip("/").rsplit("/", 1)[-1]
    if "/releases/tag/" not in final_url or not re.match(r"^v?\d+(?:\.\d+)+", tag):
        return None
    return tag


def _safe_rel_path(name: str) -> Path | None:
    norm = name.replace("\\", "/").strip("/")
    if not norm:
        return None
    parts = [p for p in norm.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." or ":" in p for p in parts):
        return None
    return Path(*parts)


def _safe_extract_zip(archive: Path, dest: Path) -> None:
    with zipfile.ZipFile(archive, "r") as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            rel = _safe_rel_path(info.filename)
            if rel is None:
                continue
            target = dest / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info, "r") as src, target.open("wb") as dst:
                shutil.copyfileobj(src, dst)


def _safe_extract_tar(archive: Path, dest: Path) -> None:
    with tarfile.open(archive, "r:gz") as tf:
        for member in tf.getmembers():
            if not member.isfile():
                continue
            rel = _safe_rel_path(member.name)
            if rel is None:
                continue
            src = tf.extractfile(member)
            if src is None:
                continue
            target = dest / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            with src, target.open("wb") as dst:
                shutil.copyfileobj(src, dst)


def _download_with_progress(url: str, dest: Path, label: str, timeout: float = 15.0) -> None:
    req = urllib.request.Request(url, headers={"User-Agent": f"ag-bypass/{__version__}"})
    with urllib.request.urlopen(req, timeout=timeout) as resp, dest.open("wb") as out:
        total_hdr = resp.headers.get("Content-Length")
        total = int(total_hdr) if total_hdr and total_hdr.isdigit() else 0
        downloaded = 0
        while chunk := resp.read(65536):
            out.write(chunk)
            downloaded += len(chunk)
            if total > 0:
                pct = min(100, int(downloaded * 100 / total))
                filled = pct // 5
                bar = "#" * filled + "-" * (20 - filled)
                sys.stdout.write(f"\r    {label}: [{bar}] {pct}% ({downloaded // 1024} KB)")
            else:
                sys.stdout.write(f"\r    {label}: {downloaded // 1024} KB")
            sys.stdout.flush()
    if sys.stdout:
        sys.stdout.write("\n")
        sys.stdout.flush()


def _resolve_extracted_root(staging: Path) -> Path:
    if (staging / "ag").is_file() and (staging / "core").is_dir():
        return staging
    for child in staging.iterdir():
        if child.is_dir() and (child / "ag").is_file() and (child / "core").is_dir():
            return child
    return staging


def _copy_update_tree(src_root: Path, app_dir: Path) -> None:
    """Copy updated files into app_dir without overwriting an existing config.json."""
    preserve_config = (app_dir / "config.json").is_file()
    for src in src_root.rglob("*"):
        if not src.is_file():
            continue
        rel = src.relative_to(src_root)
        rel_posix = rel.as_posix()
        if rel_posix.startswith(".git/") or rel_posix == ".git":
            continue
        if preserve_config and rel_posix == "config.json":
            continue
        dst = app_dir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp = dst.with_name(f".{dst.name}.{os.getpid()}.upd")
        shutil.copy2(src, tmp)
        if sys.platform != "win32" and rel_posix in _EXEC_MODES:
            os.chmod(tmp, 0o755)
        os.replace(tmp, dst)


def download_and_apply_update(tag: str, app_dir: Path, timeout: float = 15.0) -> tuple[bool, str]:
    """Download release archive for tag and update app_dir while preserving config.json."""
    resolved_app = app_dir.resolve()
    staging = resolved_app / f".ag_update_{os.getpid()}"
    try:
        staging.mkdir(parents=True, exist_ok=True)
    except PermissionError:
        hint = "от имени Администратора" if sys.platform == "win32" else "через sudo"
        return False, f"Нет прав на запись в {resolved_app}. Запустите {hint}."
    except Exception as e:
        return False, f"Не удалось создать временный каталог: {e}"

    try:
        is_win = sys.platform == "win32"
        asset_name = "ag-bypass-windows.zip" if is_win else "ag-bypass-linux-macos.tar.gz"
        urls = [
            (f"{REPO_URL}/releases/download/{tag}/{asset_name}", is_win),
            (f"{REPO_URL}/archive/refs/tags/{tag}.tar.gz", False),
        ]

        archive_path: Path | None = None
        archive_is_zip = False
        last_err: Exception | None = None
        for url, url_is_zip in urls:
            candidate = staging / ("update.zip" if url_is_zip else "update.tar.gz")
            try:
                _download_with_progress(url, candidate, f"Загрузка {tag}", timeout=timeout)
                archive_path = candidate
                archive_is_zip = url_is_zip
                break
            except Exception as e:
                last_err = e

        if archive_path is None:
            return False, f"Ошибка загрузки {tag}: {last_err}"

        extract_dir = staging / "extracted"
        extract_dir.mkdir(parents=True, exist_ok=True)
        if archive_is_zip:
            _safe_extract_zip(archive_path, extract_dir)
        else:
            _safe_extract_tar(archive_path, extract_dir)

        src_root = _resolve_extracted_root(extract_dir)
        if not (src_root / "ag").is_file() or not (src_root / "core").is_dir():
            return False, "В скачанном архиве отсутствуют файлы ag / core."

        _copy_update_tree(src_root, resolved_app)
        return True, f"Обновлено до {tag} (config.json сохранён)."
    except PermissionError:
        hint = "от имени Администратора" if sys.platform == "win32" else "через sudo"
        return False, f"Нет прав на обновление файлов в {resolved_app}. Запустите {hint}."
    except Exception as e:
        return False, f"Ошибка обновления: {e}"
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def maybe_prompt_and_update(
    app_dir: Path,
    current_version: str = __version__,
    cmd: str | None = None,
    no_check: bool = False,
) -> bool:
    """Check GitHub for a newer release on interactive runs and ask whether to update."""
    if no_check or cmd == "check" or os.environ.get("AG_NO_UPDATE_CHECK") == "1":
        return False
    if not sys.stdin or not sys.stdout:
        return False
    try:
        if not sys.stdin.isatty() or not sys.stdout.isatty():
            return False
    except Exception:
        return False

    latest = fetch_latest_version(timeout=2.5)
    if not latest or not is_newer_version(latest, current_version):
        return False

    print(f"[*] Доступна новая версия ag-bypass: {latest} (текущая: v{current_version.lstrip('v')})")
    print("    Пользовательский config.json будет сохранён.")
    try:
        ans = input("    Поставить новую версию? [Y/n] (n — продолжить на текущей): ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        print()
        return False

    if ans in ("n", "no", "н", "нет"):
        print(f"    Продолжаем на текущей версии v{current_version.lstrip('v')}.\n")
        return False

    ok, msg = download_and_apply_update(latest, app_dir)
    if ok:
        print(f"[✓] {msg}")
        print("    Перезапуск команды на новой версии...\n")
        return True

    print(f"[!] {msg}")
    print("    Продолжаем на текущей версии.\n")
    return False
