"""GitHub Pages publishing helper for docs/index.html."""

from __future__ import annotations

import shutil
import subprocess
from datetime import datetime
from pathlib import Path

from .report import get_lima_tz


def find_git_executable() -> str | None:
    """Locate git.exe on PATH or standard Windows install locations."""
    found = shutil.which("git")
    if found:
        return found
    candidates = (
        Path.home() / "AppData" / "Local" / "Programs" / "Git" / "cmd" / "git.exe",
        Path(r"C:\Program Files\Git\cmd\git.exe"),
        Path(r"C:\Program Files (x86)\Git\cmd\git.exe"),
    )
    for candidate in candidates:
        if candidate.exists():
            return str(candidate)
    return None


def publish_docs_to_github(repo_dir: Path) -> tuple[bool, str]:
    """Stage docs/index.html and docs/.nojekyll, commit if changed, and push to origin."""
    git_exe = find_git_executable()
    if not git_exe:
        return False, "No se encontró git.exe en el sistema."

    if not (repo_dir / ".git").exists():
        return False, f"La carpeta {repo_dir} aún no es un repositorio git inicializado."

    def run_git(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [git_exe, "-C", str(repo_dir), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )

    remote_check = run_git("remote")
    if remote_check.returncode != 0 or not remote_check.stdout.strip():
        return False, "No hay un repositorio remoto configurado (ej. 'origin' de GitHub)."

    add_proc = run_git("add", "docs/index.html", "docs/.nojekyll")
    if add_proc.returncode != 0:
        return False, f"Error en git add: {add_proc.stderr.strip()}"

    diff_proc = run_git("diff", "--cached", "--quiet")
    if diff_proc.returncode == 0:
        return True, "Sin cambios nuevos en docs/index.html para publicar."

    stamp = datetime.now(get_lima_tz()).strftime("%Y-%m-%d %H:%M")
    commit_proc = run_git("commit", "-m", f"Actualiza ofertas ({stamp})")
    if commit_proc.returncode != 0:
        err = commit_proc.stderr.strip() or commit_proc.stdout.strip()
        return False, f"Error en git commit: {err}"

    push_proc = run_git("push")
    if push_proc.returncode != 0:
        err = push_proc.stderr.strip() or push_proc.stdout.strip()
        return False, f"Error en git push: {err}"

    return True, f"Publicado en GitHub Pages ({stamp})."
