"""Client HTTP partagé : liste blanche d'hôtes, retry/backoff, débit limité, journal.

Toutes les requêtes réseau d'`acquisition/` passent par `HttpClient` ; la liste blanche
`ALLOWED_HOSTS` est définie ici et nulle part ailleurs (critère d'acceptation §7.5).
"""

from __future__ import annotations

import re
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx

from vueterrain import __version__

# --- liste blanche : l'unique endroit où des hôtes réseau sont déclarés -----------------------
ALLOWED_HOSTS: frozenset[str] = frozenset(
    {
        "data.geopf.fr",
        "copernicus-dem-30m.s3.amazonaws.com",
        "copernicus-dem-30m.s3.eu-central-1.amazonaws.com",
        "api.panoramax.xyz",
        "panoramax.ign.fr",
        "panoramax.openstreetmap.fr",
        "tile.openstreetmap.org",
    }
)

USER_AGENT = f"vueterrain/{__version__} (+open data)"
OGC_XML_TYPES = ("text/xml", "application/xml", "application/vnd.ogc.se_xml")
MAX_REDIRECTS = 5


class AcquisitionError(RuntimeError):
    """Erreur générique d'acquisition (réseau, service, données)."""


class NetworkUnavailableError(AcquisitionError):
    """Toutes les tentatives ont échoué par erreur de transport (réseau absent, DNS, timeout)."""


class HostNotAllowedError(AcquisitionError):
    """Requête vers un hôte absent de `ALLOWED_HOSTS`."""


class HttpStatusError(AcquisitionError):
    """Réponse HTTP d'erreur d'un service (statut et URL conservés)."""

    def __init__(self, status: int, url: str, detail: str = "") -> None:
        """Message « HTTP <statut> sur <url> » ; conserve `status` et `url`."""
        super().__init__(f"HTTP {status} sur {url} {detail}".strip())
        self.status = status
        self.url = url


class ServiceExceptionError(AcquisitionError):
    """Le serveur OGC a répondu par un document d'exception (XML) au lieu de la donnée."""


def host_of(url: str) -> str:
    """Nom d'hôte en minuscules d'une URL (chaîne vide si absent)."""
    return (urlsplit(url).hostname or "").lower()


def check_host(url: str) -> str:
    """Retourne l'hôte de `url` ou lève `HostNotAllowedError`."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme not in ("https", "http") or host not in ALLOWED_HOSTS:
        raise HostNotAllowedError(f"hôte non autorisé : {host or url!r} (liste blanche stricte)")
    return host


def parse_service_exception(text: str) -> str:
    """Message lisible d'un document d'exception OGC (ServiceException, ExceptionText)."""
    m = re.search(r"<(?:ows:)?(?:ServiceException|ExceptionText)[^>]*>(.*?)</", text, re.S)
    body = m.group(1) if m else text[:300]
    return re.sub(r"\s+", " ", re.sub(r"<[^>]*>", " ", body)).strip()


@dataclass(frozen=True, slots=True)
class RequestRecord:
    """Entrée du journal réseau : méthode, hôte, URL, statut et numéro de tentative."""

    method: str
    host: str
    url: str
    status: int | None  # None = erreur de transport
    attempt: int


class HttpClient:
    """Client httpx avec User-Agent, retry exponentiel (429/5xx/réseau) et débit limité."""

    def __init__(
        self,
        *,
        transport: httpx.BaseTransport | None = None,
        max_rps: float = 4.0,
        max_retries: int = 4,
        backoff_s: float = 0.5,
        timeout: float = 180.0,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """`transport` injectable (tests), `max_rps` débit max, retry exponentiel, sleep/clock."""
        self._client = httpx.Client(
            transport=transport,
            headers={"User-Agent": USER_AGENT},
            timeout=timeout,
            follow_redirects=False,
        )
        self.max_retries = max_retries
        self.backoff_s = backoff_s
        self.min_interval = 1.0 / max_rps if max_rps > 0 else 0.0
        self._sleep = sleep
        self._clock = clock
        self._lock = threading.Lock()
        self._last_start = -1e9
        self.requests: list[RequestRecord] = []

    # ------------------------------------------------------------------ journal
    @property
    def request_count(self) -> int:
        """Nombre de requêtes réellement émises (tentatives de retry comprises)."""
        return len(self.requests)

    def hosts_contacted(self, since: int = 0) -> set[str]:
        """Hôtes contactés (httpx + accès GDAL) depuis l'entrée `since` du journal."""
        return {r.host for r in self.requests[since:]}

    def reset_journal(self) -> None:
        """Vide le journal des requêtes."""
        self.requests.clear()

    def note_external(self, url: str) -> str:
        """Déclare un accès réseau fait hors du client (GDAL /vsicurl/) : contrôle l'hôte et
        l'inscrit au journal (compté dans `request_count`, méthode « GDAL »)."""
        host = check_host(url)
        self.requests.append(RequestRecord("GDAL", host, url, None, 0))
        return host

    # ------------------------------------------------------------------ requêtes
    def _throttle(self) -> None:
        with self._lock:
            wait = self._last_start + self.min_interval - self._clock()
            if wait > 0:
                self._sleep(wait)
            self._last_start = self._clock()

    def request(
        self,
        method: str,
        url: str,
        *,
        params: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
        ogc_check: bool = True,
        ok_statuses: tuple[int, ...] = (),
    ) -> httpx.Response:
        """Requête avec contrôle d'hôte à chaque redirection, retry et détection d'exception OGC.

        `ok_statuses` : codes 4xx à renvoyer tels quels (ex. 404 d'une dalle absente).
        """
        last: str = ""
        transport_failure = False
        for attempt in range(self.max_retries + 1):
            if attempt:
                self._sleep(self.backoff_s * 2 ** (attempt - 1))
            current = url
            current_params = params
            resp: httpx.Response | None = None
            try:
                for _ in range(MAX_REDIRECTS + 1):
                    host = check_host(current)  # AVANT l'envoi
                    self._throttle()
                    try:
                        resp = self._client.request(
                            method, current, params=current_params, headers=headers
                        )
                    except httpx.TransportError:
                        self.requests.append(RequestRecord(method, host, current, None, attempt))
                        raise
                    self.requests.append(
                        RequestRecord(
                            method, host, str(resp.request.url), resp.status_code, attempt
                        )
                    )
                    if resp.status_code in (301, 302, 303, 307, 308) and "location" in resp.headers:
                        current = urljoin(str(resp.request.url), resp.headers["location"])
                        current_params = None
                        continue
                    break
                else:
                    raise AcquisitionError(f"trop de redirections pour {url}")
            except httpx.TransportError as e:
                last = f"{type(e).__name__}: {e}"
                transport_failure = True
                continue
            assert resp is not None
            transport_failure = False
            if resp.status_code == 429 or resp.status_code >= 500:
                last = f"HTTP {resp.status_code}"
                retry_after = resp.headers.get("retry-after", "")
                if retry_after.isdigit() and attempt < self.max_retries:
                    self._sleep(min(float(retry_after), 30.0))
                continue
            if resp.status_code >= 400 and resp.status_code not in ok_statuses:
                raise HttpStatusError(
                    resp.status_code,
                    str(resp.request.url),
                    parse_service_exception(resp.text[:600]),
                )
            if ogc_check and resp.status_code < 400:
                ctype = resp.headers.get("content-type", "").split(";")[0].strip().lower()
                if ctype in OGC_XML_TYPES:
                    raise ServiceExceptionError(
                        f"exception de service sur {host_of(url)} : "
                        f"{parse_service_exception(resp.text)}"
                    )
            return resp
        raise (NetworkUnavailableError if transport_failure else AcquisitionError)(
            f"échec de {method} {url} après {self.max_retries + 1} tentatives ({last})"
        )

    def get(
        self,
        url: str,
        *,
        params: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
        ogc_check: bool = True,
        ok_statuses: tuple[int, ...] = (),
    ) -> httpx.Response:
        """GET contrôlé : hôte en liste blanche, retry, détection des exceptions OGC."""
        return self.request(
            "GET", url, params=params, headers=headers, ogc_check=ogc_check, ok_statuses=ok_statuses
        )

    def head(self, url: str, *, ok_statuses: tuple[int, ...] = (404,)) -> httpx.Response:
        """HEAD sur `url` ; un 404 est accepté par défaut (test d'existence)."""
        return self.request("HEAD", url, ogc_check=False, ok_statuses=ok_statuses)

    def close(self) -> None:
        """Ferme le client httpx sous-jacent."""
        self._client.close()


_DEFAULT: HttpClient | None = None


def default_client() -> HttpClient:
    """Client partagé du processus (créé à la demande)."""
    global _DEFAULT
    if _DEFAULT is None:
        _DEFAULT = HttpClient()
    return _DEFAULT


def set_default_client(client: HttpClient | None) -> None:
    """Remplace le client partagé du processus (None pour le réinitialiser)."""
    global _DEFAULT
    _DEFAULT = client
