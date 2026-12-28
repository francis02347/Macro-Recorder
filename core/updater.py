from __future__ import annotations

import json
import re
from dataclasses import dataclass
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from core.app_info import APP_VERSION, GITHUB_OWNER, GITHUB_REPO


@dataclass(frozen=True)
class UpdateInfo:
    version: str
    release_url: str
    release_notes: str


def _version_key(version: str) -> tuple[int, ...]:
    """Return a comparable key for simple numeric versions such as 1.2.3."""
    clean_version = version.strip().lstrip("vV")
    if not re.fullmatch(r"\d+(?:\.\d+)*", clean_version):
        raise ValueError(f"Unsupported version format: {version}")
    parts = [int(part) for part in clean_version.split(".")]
    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def check_for_update(timeout: float = 5.0) -> UpdateInfo | None:
    if (
        not GITHUB_OWNER
        or not GITHUB_REPO
        or GITHUB_OWNER == "CHANGE_ME"
        or GITHUB_REPO == "CHANGE_ME"
    ):
        raise RuntimeError("The GitHub owner and repository have not been configured.")

    endpoint = f"https://api.github.com/repos/{GITHUB_OWNER}/{GITHUB_REPO}/releases/latest"
    request = Request(
        endpoint,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "Macro-Recorder-Studio-Updater",
        },
    )

    try:
        with urlopen(request, timeout=timeout) as response:
            release = json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        if exc.code == 404:
            raise RuntimeError(
                "No hay una versión publicada en GitHub o el repositorio no es público."
            ) from exc
        raise RuntimeError(f"GitHub respondió con el error HTTP {exc.code}.") from exc
    except (URLError, TimeoutError) as exc:
        raise RuntimeError("No se pudo conectar con GitHub para buscar actualizaciones.") from exc
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError("GitHub devolvió una respuesta de actualización no válida.") from exc

    tag_name = release.get("tag_name", "")
    try:
        has_update = _version_key(tag_name) > _version_key(APP_VERSION)
    except ValueError as exc:
        raise RuntimeError("La versión publicada en GitHub no tiene un formato válido.") from exc

    if not has_update:
        return None

    # Construct the destination from the configured repository rather than trusting
    # an arbitrary URL from the API response.
    release_url = f"https://github.com/{GITHUB_OWNER}/{GITHUB_REPO}/releases/latest"
    return UpdateInfo(
        version=tag_name.lstrip("vV"),
        release_url=release_url,
        release_notes=str(release.get("body") or "").strip(),
    )
