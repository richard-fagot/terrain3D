"""Cache disque des réponses brutes (`data/cache/` par défaut, `VUETERRAIN_CACHE` pour changer).

Clé = sha256(service, couche, bbox alignée, résolution, format, complément). Écriture atomique
(fichier temporaire + `os.replace`). Les statistiques hits/misses servent aux tests et au rapport.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from vueterrain.acquisition.sources import project_root

CACHE_ENV = "VUETERRAIN_CACHE"


def default_cache_root() -> Path:
    """Racine du cache : `$VUETERRAIN_CACHE` si défini, sinon `data/cache/`."""
    env = os.environ.get(CACHE_ENV)
    return Path(env) if env else project_root() / "data" / "cache"


@dataclass(slots=True)
class CacheStats:
    """Compteurs du cache disque : succès, échecs et écritures."""

    hits: int = 0
    misses: int = 0
    writes: int = 0


class DiskCache:
    """Cache disque indexé par hash ; `enabled=False` désactive lectures et écritures."""

    def __init__(self, root: str | Path | None = None, enabled: bool = True) -> None:
        """Crée le cache sous `root` (défaut : `default_cache_root()`)."""
        self.root = Path(root) if root is not None else default_cache_root()
        self.enabled = enabled
        self.stats = CacheStats()

    @staticmethod
    def make_key(
        service: str,
        layer: str,
        bbox: Sequence[float],
        resolution: float,
        fmt: str,
        extra: str = "",
    ) -> str:
        """Clé sha256 stable de (service, couche, bbox arrondie, pas, format, extra)."""
        payload = json.dumps(
            [service, layer, [round(float(v), 6) for v in bbox], round(float(resolution), 6), fmt]
            + ([extra] if extra else []),
            ensure_ascii=True,
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def path_for(self, key: str, suffix: str = ".bin") -> Path:
        """Chemin du fichier de cache, rangé dans un sous-dossier à deux caractères."""
        return self.root / key[:2] / f"{key}{suffix}"

    def get(self, key: str, max_age_s: float | None = None, suffix: str = ".bin") -> bytes | None:
        """Contenu en cache pour `key`, ou None (absent, trop ancien, cache désactivé)."""
        if not self.enabled:
            self.stats.misses += 1
            return None
        p = self.path_for(key, suffix)
        try:
            if max_age_s is not None and time.time() - p.stat().st_mtime > max_age_s:
                self.stats.misses += 1
                return None
            data = p.read_bytes()
        except FileNotFoundError:
            self.stats.misses += 1
            return None
        self.stats.hits += 1
        return data

    def put(self, key: str, data: bytes, suffix: str = ".bin") -> Path:
        """Écrit `data` dans le cache et retourne le chemin (sans effet si désactivé)."""
        p = self.path_for(key, suffix)
        if not self.enabled:
            return p
        p.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=".tmp-")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            os.replace(tmp, p)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
        self.stats.writes += 1
        return p

    def get_or_fetch(
        self,
        key: str,
        fetch: Callable[[], bytes],
        max_age_s: float | None = None,
        suffix: str = ".bin",
        validate: Callable[[bytes], None] | None = None,
    ) -> bytes:
        """Lit le cache ou télécharge. `validate` (lève si invalide) est appelé AVANT toute
        écriture : une réponse corrompue n'empoisonne pas le cache ; une entrée déjà invalide
        est ignorée et re-téléchargée."""
        data = self.get(key, max_age_s, suffix)
        if data is not None and validate is not None:
            try:
                validate(data)
            except Exception:
                data = None
        if data is None:
            data = fetch()
            if validate is not None:
                validate(data)
            self.put(key, data, suffix)
        return data

    def size_bytes(self) -> int:
        """Taille totale des fichiers du cache, en octets."""
        if not self.root.exists():
            return 0
        return sum(f.stat().st_size for f in self.root.rglob("*.*"))
