from __future__ import annotations

import json
import re
import asyncio
import logging
import inspect
import os
import shutil
from http.cookies import SimpleCookie
from urllib.parse import parse_qs, urlsplit
from time import monotonic, time
from copy import deepcopy
from itertools import chain
from functools import partial
from collections import abc, deque, OrderedDict
from datetime import datetime, timedelta, timezone
from contextlib import suppress, asynccontextmanager
from typing import Any, Literal, Final, NoReturn, overload, cast, TYPE_CHECKING

import aiohttp
from yarl import URL

from core.translate import _
from models.channel import Channel
from network.websocket import WebsocketPool
from network.predictions import PredictionEngine
from network.integrity import acquire_integrity_token
from models.inventory import DropsCampaign
from models.open_rewards import fetch_open_rewards
from core.exceptions import (
    ExitRequest,
    GQLException,
    ReloadRequest,
    LoginException,
    MinerException,
    RequestInvalid,
    CaptchaRequired,
    RequestException,
)
from core.utils import (
    CHARS_HEX_LOWER,
    chunk,
    timestamp,
    create_nonce,
    task_wrapper,
    RateLimiter,
    AwaitableValue,
    ExponentialBackoff,
)
from core.constants import (
    CALL,
    MAX_INT,
    DUMP_PATH,
    COOKIES_PATH,
    MAX_CHANNELS,
    MAX_WEBSOCKETS,
    WS_TOPICS_LIMIT,
    GQL_QUERIES,
    WATCH_INTERVAL,
    State,
    ClientType,
    PriorityMode,
    WebsocketTopic,
)

if TYPE_CHECKING:
    from core.utils import Game
    from gui.components import GUIManager, LoginForm
    from models.channel import Stream
    from core.settings import Settings
    from models.inventory import TimedDrop
    from core.constants import ClientInfo, JsonType, GQLOperation


logger = logging.getLogger("TwitchDrops")
gql_logger = logging.getLogger("TwitchDrops.gql")
PERSISTED_QUERY_WARNING_AFTER = 15 * 60
AUTH_CLIENTS = (ClientType.ANDROID_APP, ClientType.MOBILE_WEB, ClientType.WEB)
TWITCH_BROWSER_LOGIN_URL = (
    f"https://www.twitch.tv/login?client_id={ClientType.ANDROID_APP.CLIENT_ID}&"
    f"redirect_params=client_id%3D{ClientType.ANDROID_APP.CLIENT_ID}%26"
    "redirect_uri%3Dhttps%253A%252F%252Fwww.twitch.tv%252F%26response_type%3Dtoken"
)


def _client_for_id(client_id: object) -> ClientInfo | None:
    return next((client for client in AUTH_CLIENTS if client.CLIENT_ID == client_id), None)


def auth_token_from_browser_redirect(value: str) -> str:
    redirect = urlsplit(value.strip())
    token = parse_qs(redirect.fragment).get("access_token", [""])[0]
    if redirect.hostname != "www.twitch.tv" or not token:
        raise ValueError("Paste the final Twitch address containing '#access_token='.")
    return token


async def validate_auth_token(
    token: str, *, verify_campaign_access: bool = True
) -> tuple[Any, int, int]:
    """Validate a pasted token and verify that it can read the full drops dashboard."""
    token = token.strip()
    if not 20 <= len(token) <= 512 or not token.isascii() or any(char.isspace() for char in token):
        raise ValueError("Enter only the value of Twitch's auth-token cookie.")

    timeout = aiohttp.ClientTimeout(total=30)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.get(
            "https://id.twitch.tv/oauth2/validate",
            headers={"Authorization": f"OAuth {token}"},
        ) as response:
            if response.status != 200:
                raise ValueError("Twitch rejected this auth token. Copy a current auth-token cookie.")
            validation = await response.json()

        client = _client_for_id(validation.get("client_id"))
        if client is None:
            raise ValueError(
                "This token belongs to a restricted Twitch client. Import an auth-token from twitch.tv in a desktop browser."
            )
        if not verify_campaign_access:
            return client, int(validation["user_id"]), 0

        headers = {
            "Accept": "*/*",
            "Accept-Encoding": "gzip",
            "Accept-Language": "en-US",
            "Client-Id": client.CLIENT_ID,
            "Authorization": f"OAuth {token}",
            "User-Agent": client.USER_AGENT,
            "Origin": str(client.CLIENT_URL),
            "Referer": str(client.CLIENT_URL),
        }
        headers["X-Device-Id"] = create_nonce(CHARS_HEX_LOWER, 32)
        headers["Client-Session-Id"] = create_nonce(CHARS_HEX_LOWER, 16)
        if client is ClientType.WEB:
            try:
                integrity_token, _, browser_user_agent = await acquire_integrity_token(
                    {
                        "Client-ID": client.CLIENT_ID,
                        "Authorization": f"OAuth {token}",
                        "Client-Session-Id": headers["Client-Session-Id"],
                    },
                    headers["X-Device-Id"],
                    GQL_QUERIES["Campaigns"],
                )
            except RuntimeError as exc:
                raise ValueError(str(exc)) from None
            headers["Client-Integrity"] = integrity_token
            headers["User-Agent"] = browser_user_agent

        payload: JsonType = {}
        for attempt in range(2):
            async with session.post(
                "https://gql.twitch.tv/gql", headers=headers, json=GQL_QUERIES["Campaigns"]
            ) as response:
                payload = await response.json()
            errors = payload.get("errors", []) if isinstance(payload, dict) else []
            if attempt == 0 and any(error.get("message") == "PersistedQueryNotFound" for error in errors):
                await asyncio.sleep(1)
                continue
            break
        if response.status != 200 or not isinstance(payload, dict):
            raise ValueError("Twitch could not verify campaign access for this token.")
        if any(
            error.get("message") == "failed integrity check"
            or error.get("extensions", {}).get("code") == "IntegrityCheckFailed"
            for error in payload.get("errors", [])
        ):
            raise ValueError(
                "The integrity proof passed inside Chrome, but Twitch rejected DropForge's "
                "follow-up request. This points to a request fingerprint mismatch."
            )
        current_user = (payload.get("data") or {}).get("currentUser")
        if not isinstance(current_user, dict):
            raise ValueError("This Twitch token cannot read the drops campaign list.")
        campaigns = current_user.get("dropCampaigns")
        if campaigns is not None and not isinstance(campaigns, list):
            raise ValueError("Twitch returned an invalid drops campaign list.")
        campaign_count = len(campaigns or [])

    return client, int(validation["user_id"]), campaign_count


async def import_auth_token(
    token: str,
    path: os.PathLike[str] = COOKIES_PATH,
    *,
    verify_campaign_access: bool = True,
) -> dict[str, Any]:
    """Validate and atomically store a Twitch auth-token without discarding other cookies."""
    token = token.strip()
    client, user_id, campaign_count = await validate_auth_token(
        token, verify_campaign_access=verify_campaign_access
    )
    cookie_path = os.fspath(path)
    jar = aiohttp.CookieJar()
    if os.path.exists(cookie_path):
        try:
            jar.load(cookie_path)
        except Exception as exc:
            raise ValueError("The saved Twitch session could not be read; it was not changed.") from exc
        shutil.copy2(cookie_path, f"{cookie_path}.backup")
    jar.clear(lambda cookie: cookie.key in {"auth-token", "persistent"})
    cookies = SimpleCookie()
    for name, value in (("auth-token", token), ("persistent", str(user_id))):
        cookies[name] = value
        cookies[name]["domain"] = ".twitch.tv"
        cookies[name]["path"] = "/"
        cookies[name]["secure"] = True
    jar.update_cookies(cookies, response_url=URL("https://www.twitch.tv"))
    temporary = f"{cookie_path}.new"
    jar.save(temporary)
    with suppress(OSError):
        os.chmod(temporary, 0o600)
    os.replace(temporary, cookie_path)
    return {
        "client": "Twitch web" if client is ClientType.WEB else "Twitch Android",
        "user_id": user_id,
        "campaign_count": campaign_count,
        "campaigns_verified": verify_campaign_access,
    }


async def acquire_browser_auth_token(
    message: abc.Callable[[str], None] = print,
) -> str:
    """Obtain an Android-client token through Twitch's browser login."""
    import zendriver

    client_info = ClientType.ANDROID_APP
    message(_("login", "chrome", "startup"))
    browser: Any = None
    try:
        browser = await zendriver.start()
        await browser.get(TWITCH_BROWSER_LOGIN_URL)
        message(_("login", "chrome", "login_to_complete"))
        while (
            await browser.test_connection()
            and browser.main_tab is not None
            and not str(browser.main_tab.url).startswith(
                "https://www.twitch.tv/#access_token="
            )
        ):
            await asyncio.sleep(0.5)

        if await browser.test_connection() and browser.main_tab is not None:
            match = re.search(r"[#&]access_token=([^&]+)", str(browser.main_tab.url), re.I)
            if match is not None:
                return match.group(1)
            raise LoginException(_("login", "chrome", "no_token"))
        raise LoginException(_("login", "chrome", "closed_window"))
    except FileNotFoundError as exc:
        raise LoginException("No supported Chrome or Chromium browser was found.") from exc
    finally:
        if browser is not None:
            await browser.stop()


class SkipExtraJsonDecoder(json.JSONDecoder):
    def decode(self, s: str, *args):
        # skip whitespace check
        obj, end = self.raw_decode(s)
        return obj


SAFE_LOADS = lambda s: json.loads(s, cls=SkipExtraJsonDecoder)


class _AuthState:
    def __init__(self, twitch: Twitch):
        self._twitch: Twitch = twitch
        self._lock = asyncio.Lock()
        self._integrity_lock = asyncio.Lock()
        self._logged_in = asyncio.Event()
        self.user_id: int
        self.device_id: str
        self.session_id: str
        self.access_token: str
        self.client_version: str
        self.integrity_token: str | None = None
        self.integrity_expires_at: float = 0.0
        self.integrity_user_agent: str | None = None

    def _hasattrs(self, *attrs: str) -> bool:
        return all(hasattr(self, attr) for attr in attrs)

    def _delattrs(self, *attrs: str) -> None:
        for attr in attrs:
            if hasattr(self, attr):
                delattr(self, attr)

    @staticmethod
    def _remove_auth_cookie(jar: aiohttp.CookieJar, token: str) -> None:
        jar.clear(lambda cookie: cookie.key == "auth-token" and cookie.value == token)

    @staticmethod
    def _find_cookie(jar: aiohttp.CookieJar, client_url: URL) -> Any:
        cookie = jar.filter_cookies(client_url)
        if "auth-token" in cookie:
            return cookie
        for candidate_url in (URL("https://www.twitch.tv"), URL("https://m.twitch.tv")):
            if candidate_url != client_url:
                candidate = jar.filter_cookies(candidate_url)
                if "auth-token" in candidate:
                    return candidate
        for (_, _), cookies in getattr(jar, "_cookies", {}).items():
            if "auth-token" in cookies:
                return cookies
        return cookie

    def clear(self) -> None:
        self._delattrs(
            "user_id",
            "device_id",
            "session_id",
            "access_token",
            "client_version",
        )
        self.integrity_token = None
        self.integrity_expires_at = 0.0
        self.integrity_user_agent = None
        self._logged_in.clear()

    async def _oauth_login(self) -> str:
        login_form: LoginForm = self._twitch.gui.login
        ask_auth_token = getattr(login_form, "ask_auth_token", None)
        if ask_auth_token is None:
            raise LoginException(
                "This frontend cannot open Twitch's browser login."
            )
        while True:
            imported_token = await ask_auth_token()
            if imported_token is None:
                self._twitch._client_type = ClientType.ANDROID_APP
                return await self._browser_login()
            if not imported_token:
                continue
            try:
                client, user_id, campaign_count = await validate_auth_token(imported_token)
                self._twitch._client_type = client
                logger.info(
                    "Imported Twitch session for user %s with %s visible campaigns",
                    user_id,
                    campaign_count,
                )
                return imported_token.strip()
            except ValueError as exc:
                logger.error("Failed to import Twitch session: %s", exc)
                self._twitch.print(f"Token import error: {exc}")
                if hasattr(login_form, "report_import_error"):
                    login_form.report_import_error(str(exc))

    async def _browser_login(self) -> str:
        client_info: ClientInfo = self._twitch._client_type
        if client_info is not ClientType.ANDROID_APP:
            raise RuntimeError("Browser login requires the Twitch Android client")
        return await acquire_browser_auth_token(self._twitch.print)

    async def _login(self) -> str:
        logger.info("Login flow started")
        gui_print = self._twitch.gui.print
        login_form: LoginForm = self._twitch.gui.login
        client_info: ClientInfo = self._twitch._client_type

        token_kind: str = ''
        use_chrome: bool = False
        payload: JsonType = {
            # username and password are added later
            # "username": str,
            # "password": str,
            # client ID to-be associated with the access token
            "client_id": client_info.CLIENT_ID,
            "undelete_user": False,  # purpose unknown
            "remember_me": True,  # persist the session via the cookie
            # "authy_token": str,  # 2FA token
            # "twitchguard_code": str,  # email code
            # "captcha": str,  # self-fed captcha
            # 'force_twitchguard': False,  # force email code confirmation
        }

        while True:
            login_data = await login_form.ask_login()
            payload["username"] = login_data.username
            payload["password"] = login_data.password
            # reinstate the 2FA token, if present
            payload.pop("authy_token", None)
            payload.pop("twitchguard_code", None)
            if login_data.token:
                # if there's no token kind set yet, and the user has entered a token,
                # we can immediately assume it's an authenticator token and not an email one
                if not token_kind:
                    token_kind = "authy"
                if token_kind == "authy":
                    payload["authy_token"] = login_data.token
                elif token_kind == "email":
                    payload["twitchguard_code"] = login_data.token

            # use fancy headers to mimic the twitch android app
            headers = {
                "Accept": "application/vnd.twitchtv.v3+json",
                "Accept-Encoding": "gzip",
                "Accept-Language": "en-US",
                "Client-Id": client_info.CLIENT_ID,
                "Content-Type": "application/json; charset=UTF-8",
                "Host": "passport.twitch.tv",
                "User-Agent": client_info.USER_AGENT,
                "X-Device-Id": self.device_id,
                # "X-Device-Id": ''.join(random.choices('0123456789abcdef', k=32)),
            }
            async with self._twitch.request(
                "POST", "https://passport.twitch.tv/login", headers=headers, json=payload
            ) as response:
                login_response: JsonType = await response.json(loads=SAFE_LOADS)

            # Feed this back in to avoid running into CAPTCHA if possible
            if "captcha_proof" in login_response:
                payload["captcha"] = {"proof": login_response["captcha_proof"]}

            # Error handling
            if "error_code" in login_response:
                error_code: int = login_response["error_code"]
                logger.info(f"Login error code: {error_code}")
                if error_code == 1000:
                    logger.info("1000: CAPTCHA is required")
                    use_chrome = True
                    break
                elif error_code in (2004, 3001):
                    logger.info("3001: Login failed due to incorrect username or password")
                    gui_print(_("login", "incorrect_login_pass"))
                    if error_code == 2004:
                        # invalid username
                        login_form.clear(login=True)
                    login_form.clear(password=True)
                    continue
                elif error_code in (
                    3012,  # Invalid authy token
                    3023,  # Invalid email code
                ):
                    logger.info("3012/23: Login failed due to incorrect 2FA code")
                    if error_code == 3023:
                        token_kind = "email"
                        gui_print(_("login", "incorrect_email_code"))
                    else:
                        token_kind = "authy"
                        gui_print(_("login", "incorrect_twofa_code"))
                    login_form.clear(token=True)
                    continue
                elif error_code in (
                    3011,  # Authy token needed
                    3022,  # Email code needed
                ):
                    # 2FA handling
                    logger.info("3011/22: 2FA token required")
                    # user didn't provide a token, so ask them for it
                    if error_code == 3022:
                        token_kind = "email"
                        gui_print(_("login", "email_code_required"))
                    else:
                        token_kind = "authy"
                        gui_print(_("login", "twofa_code_required"))
                    continue
                elif error_code >= 5000:
                    # Special errors, usually from Twitch telling the user to "go away"
                    # We print the code out to inform the user, and just use chrome flow instead
                    # {
                    #     "error_code":5023,
                    #     "error":"Please update your app to continue",
                    #     "error_description":"client is not supported for this feature"
                    # }
                    # {
                    #     "error_code":5027,
                    #     "error":"Please update your app to continue",
                    #     "error_description":"client blocked from this operation"
                    # }
                    gui_print(_("login", "error_code").format(error_code=error_code))
                    logger.info(str(login_response))
                    use_chrome = True
                    break
                else:
                    ext_msg = str(login_response)
                    logger.info(ext_msg)
                    raise LoginException(ext_msg)
            # Success handling
            if "access_token" in login_response:
                self.access_token = cast(str, login_response["access_token"])
                logger.info("Access token granted")
                login_form.clear()
                break

        if use_chrome:
            # await self._chrome_login()
            raise CaptchaRequired()

        if hasattr(self, "access_token"):
            return self.access_token
        raise LoginException("Login flow finished without setting the access token")

    def headers(self, *, user_agent: str = '', gql: bool = False) -> JsonType:
        client_info: ClientInfo = self._twitch._client_type
        headers = {
            "Accept": "*/*",
            "Accept-Encoding": "gzip",
            "Accept-Language": "en-US",
            "Pragma": "no-cache",
            "Cache-Control": "no-cache",
            "Client-Id": client_info.CLIENT_ID,
        }
        if user_agent:
            headers["User-Agent"] = user_agent
        if hasattr(self, "session_id"):
            headers["Client-Session-Id"] = self.session_id
        # if hasattr(self, "client_version"):
            # headers["Client-Version"] = self.client_version
        if hasattr(self, "device_id"):
            headers["X-Device-Id"] = self.device_id
        if gql:
            headers["Origin"] = str(client_info.CLIENT_URL)
            headers["Referer"] = str(client_info.CLIENT_URL)
            if hasattr(self, "access_token"):
                headers["Authorization"] = f"OAuth {self.access_token}"
            if getattr(self, "integrity_token", None):
                headers["Client-Integrity"] = self.integrity_token
        return headers

    async def get_integrity_token(self, *, force_refresh: bool = False) -> str | None:
        if self._twitch._client_type is not ClientType.WEB:
            return None
        now = time()
        if not force_refresh and self.integrity_token and now < (self.integrity_expires_at - 60):
            return self.integrity_token

        async with self._integrity_lock:
            now = time()
            if not force_refresh and self.integrity_token and now < (self.integrity_expires_at - 60):
                return self.integrity_token

            try:
                (
                    self.integrity_token,
                    self.integrity_expires_at,
                    self.integrity_user_agent,
                ) = await acquire_integrity_token(
                    {
                        "Client-ID": ClientType.WEB.CLIENT_ID,
                        "Authorization": f"OAuth {self.access_token}",
                        "Client-Session-Id": self.session_id,
                    },
                    self.device_id,
                )
                logger.debug("Acquired Twitch Client-Integrity token")
                return self.integrity_token
            except RuntimeError as exc:
                logger.warning("Failed to obtain Twitch browser integrity: %s", exc)

            return self.integrity_token

    async def validate(self):
        async with self._lock:
            await self._validate()

    async def _validate(self):
        if not hasattr(self, "session_id"):
            self.session_id = create_nonce(CHARS_HEX_LOWER, 16)
        if not self._hasattrs("device_id", "access_token", "user_id"):
            session = await self._twitch.get_session()
            jar = cast(aiohttp.CookieJar, session.cookie_jar)
            client_info: ClientInfo = self._twitch._client_type
        if not self._hasattrs("device_id"):
            async with self._twitch.request(
                "GET", client_info.CLIENT_URL, headers=self.headers()
            ) as response:
                page_html = await response.text("utf8")
                assert page_html is not None
            #     match = re.search(r'twilightBuildID="([-a-z0-9]+)"', page_html)
            # if match is None:
            #     raise MinerException("Unable to extract client_version")
            # self.client_version = match.group(1)
            # doing the request ends up setting the "unique_id" value in the cookie
            cookie = jar.filter_cookies(client_info.CLIENT_URL)
            self.device_id = cookie["unique_id"].value
        if not self._hasattrs("access_token", "user_id"):
            # looks like we're missing something
            login_form: LoginForm = self._twitch.gui.login
            logger.info("Checking login")
            login_form.update(_("gui", "login", "logging_in"), None)
            for client_mismatch_attempt in range(2):
                for invalid_token_attempt in range(2):
                    cookie = self._find_cookie(jar, client_info.CLIENT_URL)
                    if "auth-token" not in cookie:
                        self.access_token = await self._oauth_login()
                        cookie["auth-token"] = self.access_token
                    elif not hasattr(self, "access_token"):
                        logger.info("Restoring session from cookie")
                        self.access_token = cookie["auth-token"].value
                    # validate the auth token, by obtaining user_id
                    async with self._twitch.request(
                        "GET",
                        "https://id.twitch.tv/oauth2/validate",
                        headers={"Authorization": f"OAuth {self.access_token}"}
                    ) as response:
                        if response.status == 401:
                            # the access token we have is invalid - clear the cookie and reauth
                            logger.info("Restored session is invalid")
                            assert client_info.CLIENT_URL.host is not None
                            jar.clear_domain(client_info.CLIENT_URL.host)
                            continue
                        elif response.status == 200:
                            validate_response = await response.json()
                            break
                else:
                    raise RuntimeError("Login verification failure (step #2)")
                # Existing Android and browser sessions can both access the full drops API.
                restored_client = _client_for_id(validate_response["client_id"])
                if restored_client is not None:
                    self._twitch._client_type = client_info = restored_client
                    session.headers["User-Agent"] = restored_client.USER_AGENT
                    break
                # Remove only the incompatible token. Other saved sessions must survive.
                logger.info("Cookie client ID mismatch")
                self._remove_auth_cookie(jar, self.access_token)
                self._delattrs("access_token")
                jar.save(COOKIES_PATH)
            else:
                raise RuntimeError("Login verification failure (step #1)")
            self.user_id = int(validate_response["user_id"])
            cookie["persistent"] = str(self.user_id)
            logger.info(f"Login successful, user ID: {self.user_id}")
            login_form.update(_("gui", "login", "logged_in"), self.user_id)
            # update our cookie and save it
            jar.update_cookies(cookie, client_info.CLIENT_URL)
            for alt_url in (URL("https://www.twitch.tv"), URL("https://m.twitch.tv")):
                if alt_url != client_info.CLIENT_URL:
                    jar.update_cookies(cookie, alt_url)
            jar.save(COOKIES_PATH)
            try:
                await self.get_integrity_token()
            except Exception as exc:
                logger.debug("Initial integrity token fetch error: %s", exc)
        self._logged_in.set()

    def invalidate(self, *, delete_cookies: bool = False) -> None:
        access_token = getattr(self, "access_token", None)
        self._delattrs("access_token", "user_id")
        self.integrity_token = None
        self.integrity_expires_at = 0.0
        self.integrity_user_agent = None
        session = self._twitch._session
        if session is None:
            return
        cookie_jar = cast(aiohttp.CookieJar, session.cookie_jar)
        client_info: ClientInfo = self._twitch._client_type
        if access_token is not None:
            self._remove_auth_cookie(cookie_jar, access_token)
        if delete_cookies:
            cookie_jar.clear_domain(client_info.CLIENT_URL.host)
            COOKIES_PATH.unlink(missing_ok=True)


class Twitch:
    def __init__(
        self,
        settings: Settings,
        gui_factory: abc.Callable[[Twitch], Any] | None = None,
    ):
        self.settings: Settings = settings
        # State management
        self._state: State = State.IDLE
        self._state_change = asyncio.Event()
        self.wanted_games: list[Game] = []
        self.badge_farming: bool = False
        self.inventory: list[DropsCampaign] = []
        self._drops: dict[str, TimedDrop] = {}
        self._campaigns: dict[str, DropsCampaign] = {}
        self._open_reward_pending: dict[
            str, tuple[tuple[bool, str, int, int], int, datetime]
        ] = {}
        self._mnt_triggers: deque[datetime] = deque()
        # NOTE: GQL is pretty volatile and breaks everything if one runs into their rate limit.
        # Do not modify the default, safe values.
        self._qgl_limiter = RateLimiter(capacity=5, window=1)
        # Client type, session and auth
        self._client_type: ClientInfo = ClientType.MOBILE_WEB
        self._session: aiohttp.ClientSession | None = None
        self._auth_state: _AuthState = _AuthState(self)
        # Frontend manager. The default remains the Tk GUI, but CLI/TUI entry points can inject
        # a compatible manager without importing Tk-only dependencies.
        if gui_factory is None:
            from gui.components import GUIManager

            gui_factory = GUIManager
        self.gui: GUIManager | Any = gui_factory(self)
        # Storing and watching channels
        self.channels: OrderedDict[int, Channel] = OrderedDict()
        self.watching_channel: AwaitableValue[Channel] = AwaitableValue()
        self._watching_task: asyncio.Task[None] | None = None
        self._watching_restart = asyncio.Event()
        # Websocket
        self.websocket = WebsocketPool(self)
        self.predictions = PredictionEngine(self)
        # Maintenance task
        self._mnt_task: asyncio.Task[None] | None = None

    async def get_session(self) -> aiohttp.ClientSession:
        if (session := self._session) is not None:
            if session.closed:
                raise RuntimeError("Session is closed")
            return session
        # load in cookies
        cookie_jar = aiohttp.CookieJar()
        try:
            if COOKIES_PATH.exists():
                cookie_jar.load(COOKIES_PATH)
        except Exception:
            # if loading in the cookies file ends up in an error, just ignore it
            # clear the jar, just in case
            cookie_jar.clear()
        # create timeouts
        # connection quality mulitiplier determines the magnitude of timeouts
        connection_quality = self.settings.connection_quality
        if connection_quality < 1:
            connection_quality = self.settings.connection_quality = 1
        elif connection_quality > 6:
            connection_quality = self.settings.connection_quality = 6
        timeout = aiohttp.ClientTimeout(
            sock_connect=5*connection_quality,
            total=10*connection_quality,
        )
        # create session, limited to 50 connections at maximum
        connector = aiohttp.TCPConnector(limit=50)
        self._session = aiohttp.ClientSession(
            timeout=timeout,
            connector=connector,
            cookie_jar=cookie_jar,
            headers={"User-Agent": self._client_type.USER_AGENT},
        )
        return self._session

    async def shutdown(self) -> None:
        start_time = time()
        self.stop_watching()
        if self._watching_task is not None:
            self._watching_task.cancel()
            self._watching_task = None
        if self._mnt_task is not None:
            self._mnt_task.cancel()
            self._mnt_task = None
        self.predictions.stop()
        # stop websocket, close session and save cookies
        await self.websocket.stop(clear_topics=True)
        if self._session is not None:
            cookie_jar = cast(aiohttp.CookieJar, self._session.cookie_jar)
            # clear empty cookie entries off the cookies file before saving
            # NOTE: Unfortunately, aiohttp provides no easy way of clearing empty cookies,
            # so we need to access the private '_cookies' attribute for this.
            for cookie_key, cookie in list(cookie_jar._cookies.items()):
                if not cookie:
                    del cookie_jar._cookies[cookie_key]
            cookie_jar.save(COOKIES_PATH)
            await self._session.close()
            self._session = None
        self._drops.clear()
        self.channels.clear()
        self.inventory.clear()
        self._auth_state.clear()
        self.wanted_games.clear()
        self._mnt_triggers.clear()
        # wait at least half a second + whatever it takes to complete the closing
        # this allows aiohttp to safely close the session
        await asyncio.sleep(start_time + 0.5 - time())

    def wait_until_login(self) -> abc.Coroutine[Any, Any, Literal[True]]:
        return self._auth_state._logged_in.wait()

    def change_state(self, state: State) -> None:
        if self._state is not State.EXIT:
            # prevent state changing once we switch to exit state
            self._state = state
        self._state_change.set()

    def state_change(self, state: State) -> abc.Callable[[], None]:
        # this is identical to change_state, but defers the call
        # perfect for GUI usage
        return partial(self.change_state, state)

    def close(self):
        """
        Called when the application is requested to close by the user,
        usually by the console or application window being closed.
        """
        self.change_state(State.EXIT)

    def prevent_close(self):
        """
        Called when the application window has to be prevented from closing, even after the user
        closes it with X. Usually used solely to display tracebacks from the closing sequence.
        """
        self.gui.prevent_close()

    def print(self, message: str):
        """
        Can be used to print messages within the GUI.
        """
        self.gui.print(message)

    def save(self, *, force: bool = False) -> None:
        """
        Saves the application state.
        """
        self.gui.save(force=force)
        self.settings.save(force=force)

    def mark_badge_complete(self, drop: TimedDrop) -> None:
        if drop.is_claimed:
            return
        drop.is_claimed = True
        self.settings.completed_badges.add(drop.id)
        self.settings.alter()
        self.settings.save()
        message = f"Free badge completed: {drop.name} ({drop.campaign.game})"
        logger.info(message)
        self.print(message)
        self.change_state(State.INVENTORY_FETCH)

    def _try_badge_fallback(self) -> bool:
        if not self.settings.auto_farm_badges or self.badge_farming:
            return False
        self.badge_farming = True
        self.print("Priority work is idle; checking free watch-time badges.")
        self.change_state(State.GAMES_UPDATE)
        return True

    def get_priority(self, channel: Channel) -> tuple[int, int]:
        """
        Return a priority number for a given channel.

        0 has the highest priority.
        Higher numbers -> lower priority.
        MAX_INT (a really big number) signifies the lowest possible priority.
        """
        if (
            (game := channel.game) is None  # None when OFFLINE or no game set
            or game not in self.wanted_games  # we don't care about the played game
        ):
            game_priority = MAX_INT
        else:
            game_priority = self.wanted_games.index(game)
        login = channel._login.lower()
        streamer_priority = (
            self.settings.streamers.index(login)
            if login in self.settings.streamers
            else MAX_INT
        )
        return game_priority, streamer_priority

    @staticmethod
    def _viewers_key(channel: Channel) -> int:
        if (viewers := channel.viewers) is not None:
            return viewers
        return -1

    async def run(self):
        if self.settings.dump:
            with open(DUMP_PATH, 'w', encoding="utf8"):
                # replace the existing file with an empty one
                pass
        while True:
            try:
                await self._run()
                break
            except ReloadRequest:
                await self.shutdown()
            except ExitRequest:
                break
            except aiohttp.ContentTypeError as exc:
                raise RequestException(_("login", "unexpected_content")) from exc

    async def _run(self):
        """
        Main method that runs the whole client.

        Here, we manage several things, specifically:
        • Fetching the drops inventory to make sure that everything we can claim, is claimed
        • Selecting a stream to watch, and watching it
        • Changing the stream that's being watched if necessary
        """
        await self._start_frontend()
        auth_state = await self.get_auth()
        await self.websocket.start()
        # NOTE: watch task is explicitly restarted on each new run
        if self._watching_task is not None:
            self._watching_task.cancel()
        self._watching_task = asyncio.create_task(self._watch_loop())
        # Add default topics
        self.websocket.add_topics([
            WebsocketTopic("User", "Drops", auth_state.user_id, self.process_drops),
            WebsocketTopic(
                "User", "Notifications", auth_state.user_id, self.process_notifications
            ),
        ])
        self.sync_prediction_user_topics()
        full_cleanup: bool = False
        channels: Final[OrderedDict[int, Channel]] = self.channels
        self.change_state(State.INVENTORY_FETCH)
        while True:
            if self._state is State.IDLE:
                if self.settings.dump:
                    self.gui.close()
                    continue
                self.gui.tray.change_icon("idle")
                self.gui.status.update(_("gui", "status", "idle"))
                self.stop_watching()
                # clear the flag and wait until it's set again
                self._state_change.clear()
            elif self._state is State.INVENTORY_FETCH:
                self.badge_farming = False
                self.gui.tray.change_icon("maint")
                # ensure the websocket is running
                await self.websocket.start()
                await self.fetch_inventory()
                self.gui.set_games({game for campaign in self.inventory for game in campaign.games})
                # Save state on every inventory fetch
                self.save()
                self.change_state(State.GAMES_UPDATE)
            elif self._state is State.GAMES_UPDATE:
                # claim drops from expired and active campaigns
                for campaign in self.inventory:
                    if not campaign.upcoming:
                        for drop in campaign.drops:
                            if drop.can_claim:
                                await drop.claim()
                # figure out which games we want
                self.wanted_games.clear()
                exclude = self.settings.exclude
                priority = self.settings.priority
                priority_mode = self.settings.priority_mode
                priority_only = priority_mode is PriorityMode.PRIORITY_ONLY
                next_hour = datetime.now(timezone.utc) + timedelta(hours=1)
                # sorted_campaigns: list[DropsCampaign] = list(self.inventory)
                sorted_campaigns: list[DropsCampaign] = self.inventory
                if not priority_only:
                    if priority_mode is PriorityMode.ENDING_SOONEST:
                        sorted_campaigns.sort(key=lambda c: c.ends_at)
                    elif priority_mode is PriorityMode.LOW_AVBL_FIRST:
                        sorted_campaigns.sort(key=lambda c: c.availability)
                sorted_campaigns.sort(
                    key=lambda c: (
                        priority.index(c.game.name) if c.game.name in priority else MAX_INT
                    )
                )
                for campaign in sorted_campaigns:
                    for game in campaign.games:
                        if (
                            game not in self.wanted_games
                            and game.name not in exclude
                            and (
                                self.badge_farming
                                or not priority_only
                                or game.name in priority
                            )
                            and campaign.can_earn_within(next_hour)
                        ):
                            self.wanted_games.append(game)
                if self.badge_farming:
                    if self.wanted_games:
                        names = [game.name for game in self.wanted_games]
                        preview = ", ".join(names[:8])
                        if len(names) > 8:
                            preview += f" (+{len(names) - 8} more)"
                        label = "category" if len(names) == 1 else "categories"
                        self.print(
                            f"Free badge fallback found {len(names)} {label}: {preview}"
                        )
                        callback = getattr(self.gui, "badge_farming_started", None)
                        if callback is not None:
                            callback(self.wanted_games)
                    else:
                        self.print("No free watch-time badge drops are currently farmable.")
                full_cleanup = True
                self.restart_watching()
                self.change_state(State.CHANNELS_CLEANUP)
            elif self._state is State.CHANNELS_CLEANUP:
                self.gui.status.update(_("gui", "status", "cleanup"))
                if not self.wanted_games or full_cleanup:
                    # no games selected or we're doing full cleanup: remove everything
                    to_remove_channels: list[Channel] = list(channels.values())
                else:
                    # remove all channels that:
                    to_remove_channels = [
                        channel
                        for channel in channels.values()
                        if (
                            not channel.acl_based  # aren't ACL-based
                            and (
                                channel.offline  # and are offline
                                # or online but aren't streaming the game we want anymore
                                or (channel.game is None or channel.game not in self.wanted_games)
                            )
                        )
                    ]
                full_cleanup = False
                if to_remove_channels:
                    to_remove_topics: list[str] = []
                    for channel in to_remove_channels:
                        to_remove_topics.append(
                            WebsocketTopic.as_str("Channel", "StreamState", channel.id)
                        )
                        to_remove_topics.append(
                            WebsocketTopic.as_str("Channel", "StreamUpdate", channel.id)
                        )
                        to_remove_topics.append(
                            WebsocketTopic.as_str("Channel", "Predictions", channel.id)
                        )
                    self.websocket.remove_topics(to_remove_topics)
                    for channel in to_remove_channels:
                        del channels[channel.id]
                        channel.remove()
                    del to_remove_channels, to_remove_topics
                if self.wanted_games or self.settings.streamers:
                    self.change_state(State.CHANNELS_FETCH)
                else:
                    if not self._try_badge_fallback():
                        # with no games available, we switch to IDLE after cleanup
                        self.print(_("status", "no_campaign"))
                        campaign_summary = self._idle_campaign_summary()
                        if campaign_summary is not None:
                            self.print(campaign_summary)
                        self.change_state(State.IDLE)
            elif self._state is State.CHANNELS_FETCH:
                self.gui.status.update(_("gui", "status", "gathering"))
                # start with all current channels, clear the memory and GUI
                new_channels: set[Channel] = set(channels.values())
                channels.clear()
                self.gui.channels.clear()
                # gather and add ACL channels from campaigns
                # NOTE: we consider only campaigns that can be progressed
                # NOTE: we use another set so that we can set them online separately
                no_acl: dict[Game, bool] = {}
                offer_check_games: set[Game] = set()
                acl_channels: set[Channel] = set()
                next_hour = datetime.now(timezone.utc) + timedelta(hours=1)
                for campaign in self.inventory:
                    if (
                        any(game in self.wanted_games for game in campaign.games)
                        and campaign.can_earn_within(next_hour)
                    ):
                        if campaign.allowed_channels:
                            acl_channels.update(campaign.allowed_channels)
                        else:
                            for game in campaign.games:
                                if game not in self.wanted_games:
                                    continue
                                no_acl[game] = no_acl.get(game, True) and bool(
                                    campaign.requires_drops_enabled
                                )
                                if campaign.requires_offer_check:
                                    offer_check_games.add(game)
                # remove all ACL channels that already exist from the other set
                acl_channels.difference_update(new_channels)
                # use the other set to set them online if possible
                await self.bulk_check_online(acl_channels)
                # finally, add them as new channels
                new_channels.update(acl_channels)
                offer_candidates: set[Channel] = set()
                for game, drops_enabled in no_acl.items():
                    # for every campaign without an ACL, for it's game,
                    # add a list of live channels with drops enabled
                    found = set(await self.get_live_streams(game, drops_enabled=drops_enabled))
                    new_channels.update(found)
                    if game in offer_check_games:
                        offer_candidates.update(found)
                if offer_candidates:
                    await self.bulk_check_online(offer_candidates, check_available=True)
                new_channels.update(await self.get_streamer_channels())
                # sort them descending by viewers, by priority and by game priority
                # NOTE: Viewers sort also ensures ONLINE channels are sorted to the top
                # NOTE: We can drop using the set now, because there's no more channels being added
                ordered_channels: list[Channel] = sorted(
                    new_channels, key=self._viewers_key, reverse=True
                )
                ordered_channels.sort(key=lambda ch: ch.acl_based, reverse=True)
                ordered_channels.sort(key=self.get_priority)
                preferred = [
                    channel
                    for channel in ordered_channels
                    if channel._login.lower() in self.settings.streamers
                ]
                channel_limit = MAX_CHANNELS
                if self.predictions.enabled:
                    total_topic_capacity = MAX_WEBSOCKETS * WS_TOPICS_LIMIT
                    channel_limit = min(
                        channel_limit,
                        max(1, (total_topic_capacity - 4 - len(self.settings.streamers)) // 2),
                    )
                selected = set(preferred[:channel_limit])
                for channel in ordered_channels:
                    if len(selected) >= channel_limit:
                        break
                    selected.add(channel)
                ordered_channels = [
                    channel for channel in ordered_channels if channel in selected
                ]
                # ensure that we won't end up with more channels than we can handle
                # NOTE: we trim from the end because that's where the non-priority,
                # offline (or online but low viewers) channels end up
                to_remove_channels = new_channels.difference(selected)
                if to_remove_channels:
                    # tracked channels and gui were cleared earlier, so no need to do it here
                    # just make sure to unsubscribe from their topics
                    to_remove_topics = []
                    for channel in to_remove_channels:
                        to_remove_topics.append(
                            WebsocketTopic.as_str("Channel", "StreamState", channel.id)
                        )
                        to_remove_topics.append(
                            WebsocketTopic.as_str("Channel", "StreamUpdate", channel.id)
                        )
                        to_remove_topics.append(
                            WebsocketTopic.as_str("Channel", "Predictions", channel.id)
                        )
                    self.websocket.remove_topics(to_remove_topics)
                    del to_remove_channels, to_remove_topics
                # set our new channel list
                for channel in ordered_channels:
                    channels[channel.id] = channel
                    channel.display(add=True)
                # subscribe to these channel's state updates
                to_add_topics: list[WebsocketTopic] = []
                for channel_id in channels:
                    to_add_topics.append(
                        WebsocketTopic(
                            "Channel", "StreamState", channel_id, self.process_stream_state
                        )
                    )
                    to_add_topics.append(
                        WebsocketTopic(
                            "Channel", "StreamUpdate", channel_id, self.process_stream_update
                        )
                    )
                    channel = channels[channel_id]
                    if (
                        self.predictions.enabled
                        and channel._login.lower() in self.settings.streamers
                    ):
                        to_add_topics.append(
                            WebsocketTopic(
                                "Channel", "Predictions", channel_id,
                                self.predictions.process_channel,
                            )
                        )
                self.websocket.add_topics(to_add_topics)
                self.predictions.register_channels(list(channels.values()))
                # relink watching channel after cleanup,
                # or stop watching it if it no longer qualifies
                # NOTE: this replaces 'self.watching_channel's internal value with the new object
                watching_channel = self.watching_channel.get_with_default(None)
                if watching_channel is not None:
                    new_watching: Channel | None = channels.get(watching_channel.id)
                    if new_watching is not None and (
                        self.can_watch(new_watching) or self.can_idle_watch(new_watching)
                    ):
                        self.watch(new_watching, update_status=False)
                    else:
                        # we've removed a channel we were watching
                        self.stop_watching()
                    del new_watching
                # pre-display the active drop with a substracted minute
                for channel in channels.values():
                    # check if there's any channels we can watch first
                    if self.can_watch(channel):
                        if (
                            (active_campaign := self.get_active_campaign(channel)) is not None
                            and (active_drop := active_campaign.first_drop) is not None
                        ):
                            active_drop.display(countdown=False, subone=True)
                        break
                self.change_state(State.CHANNEL_SWITCH)
                del (
                    no_acl,
                    offer_check_games,
                    offer_candidates,
                    acl_channels,
                    new_channels,
                    to_add_topics,
                    ordered_channels,
                    watching_channel,
                )
            elif self._state is State.CHANNEL_SWITCH:
                if self.settings.dump:
                    self.gui.close()
                    continue
                self.gui.status.update(_("gui", "status", "switching"))
                # Change into the selected channel, stay in the watching channel,
                # or select a new channel that meets the required conditions
                new_watching = None
                selected_channel = self.gui.channels.get_selection()
                if selected_channel is not None and self.can_watch(selected_channel):
                    # selected channel is checked first, and set as long as we can watch it
                    new_watching = selected_channel
                else:
                    # other channels additionally need to have a good reason
                    # for a switch (including the watching one)
                    # NOTE: we need to sort the channels every time because one channel
                    # can end up streaming any game - channels aren't game-tied
                    for channel in sorted(channels.values(), key=self.get_priority):
                        if self.should_switch(channel):
                            new_watching = channel
                            break
                watching_channel = self.watching_channel.get_with_default(None)
                if new_watching is not None:
                    # if we have a better switch target - do so
                    self.watch(new_watching)
                    # break the state change chain by clearing the flag
                    self._state_change.clear()
                elif watching_channel is not None and self.can_watch(watching_channel):
                    # otherwise, continue watching what we had before
                    self.gui.status.update(
                        _("status", "watching").format(channel=watching_channel.name)
                    )
                    # break the state change chain by clearing the flag
                    self._state_change.clear()
                else:
                    if self._try_badge_fallback():
                        pass
                    elif idle_channel := next(
                        (
                            channel
                            for channel in sorted(channels.values(), key=self.get_priority)
                            if self.should_idle_switch(channel)
                        ),
                        None,
                    ):
                        self.watch(idle_channel)
                        self._state_change.clear()
                    elif watching_channel is not None and self.can_idle_watch(watching_channel):
                        self.gui.status.update(
                            _("status", "watching").format(channel=watching_channel.name)
                        )
                        self._state_change.clear()
                    else:
                        # not watching anything and there isn't anything to watch either
                        self.print(_("status", "no_channel"))
                        channel_summary = self._idle_channel_summary()
                        if channel_summary is not None:
                            self.print(channel_summary)
                        self.change_state(State.IDLE)
                del new_watching, selected_channel, watching_channel
            elif self._state is State.EXIT:
                self.gui.tray.change_icon("pickaxe")
                self.gui.status.update(_("gui", "status", "exiting"))
                # we've been requested to exit the application
                break
            elif self._state is State.RESTART:
                raise ReloadRequest()
            await self._state_change.wait()

    def sync_prediction_user_topics(self) -> None:
        user_id = getattr(self._auth_state, "user_id", None)
        if user_id is None:
            return
        topics = [
            WebsocketTopic(
                "User", "CommunityPoints", user_id, self.predictions.process_points
            ),
            WebsocketTopic(
                "User", "Predictions", user_id, self.predictions.process_user
            ),
        ]
        if self.predictions.enabled:
            self.websocket.add_topics(topics)
        else:
            self.websocket.remove_topics([str(topic) for topic in topics])

    async def _watch_sleep(self, delay: float) -> None:
        # we use wait_for here to allow an asyncio.sleep-like that can be ended prematurely
        with suppress(asyncio.TimeoutError):
            await asyncio.wait_for(self._watching_restart.wait(), timeout=delay)
        self._watching_restart.clear()

    @task_wrapper(critical=True)
    async def _watch_loop(self) -> NoReturn:
        interval: float = WATCH_INTERVAL.total_seconds()
        next_progress = monotonic() + 20
        next_points_claim = monotonic()
        while True:
            channel: Channel = await self.watching_channel.get()
            if not channel.online:
                # if the channel isn't online anymore, we stop watching it
                self.stop_watching()
                if self.badge_farming:
                    # Refreshing the inventory rebuilds the free-badge candidates and
                    # immediately returns normal drop work to the front of the queue.
                    self.change_state(State.INVENTORY_FETCH)
                continue
            if (
                getattr(self.settings, "skip_unfinishable_drops", False)
                and not self.can_watch(channel)
                and not self.can_idle_watch(channel)
            ):
                self.print(f"No finishable drops remain on {channel.name}; checking the next category.")
                self.stop_watching()
                self.change_state(
                    State.INVENTORY_FETCH if self.badge_farming else State.GAMES_UPDATE
                )
                continue
            stream = channel._stream
            started = monotonic()
            succeeded: bool = await channel.send_watch()
            if not succeeded:
                logger.log(CALL, f"Watch requested failed for channel: {channel.name}")
            await self._watch_sleep(max(0, 10 - (monotonic() - started)))
            if stream is None or not channel._watch_current(stream):
                continue
            if monotonic() >= next_points_claim:
                next_points_claim = monotonic() + 5 * 60
                try:
                    await channel.claim_bonus()
                except Exception:
                    logger.debug("Channel points bonus check failed", exc_info=True)
            if (
                succeeded
                and monotonic() >= next_progress
                and self.gui.progress.minute_almost_done()
            ):
                next_progress = monotonic() + interval
                # If the previous update was more than ~60s ago, and the progress tracker
                # isn't counting down anymore, that means Twitch has temporarily
                # stopped reporting drop's progress. To ensure the timer keeps at least somewhat
                # accurate time, we can use GQL to query for the current drop,
                # or even "pretend" mining as a last resort option.
                handled: bool = False

                # Solution 1: use GQL to query for the currently mined drop status
                try:
                    context = await asyncio.wait_for(
                        self.gql_request(
                            GQL_QUERIES["CurrentDrop"].with_variables(
                                {"channelID": str(channel.id)}
                            )
                        ),
                        timeout=5,
                    )
                    drop_data: JsonType | None = (
                        context["data"]["currentUser"]["dropCurrentSession"]
                    )
                except (GQLException, TimeoutError):
                    drop_data = None
                if not channel._watch_current(stream):
                    continue
                if drop_data is not None:
                    gql_drop: TimedDrop | None = self._drops.get(drop_data["dropID"])
                    if gql_drop is not None and gql_drop.can_earn(channel):
                        gql_drop.update_minutes(drop_data["currentMinutesWatched"])
                        drop_text: str = (
                            f"{gql_drop.name} ({gql_drop.campaign.game}, "
                            f"{gql_drop.current_minutes}/{gql_drop.required_minutes})"
                        )
                        logger.log(CALL, f"Drop progress from GQL: {drop_text}")
                        handled = True

                # Solution 2: If GQL fails, figure out which campaign we're most likely mining
                # right now, and then bump up the minutes on it's drops
                if not handled:
                    if (active_campaign := self.get_active_campaign(channel)) is not None:
                        active_campaign.bump_minutes(channel)
                        # NOTE: This usually gets overwritten below
                        drop_text = f"Unknown drop ({active_campaign.game})"
                        if (active_drop := active_campaign.first_drop) is not None:
                            active_drop.display()
                            drop_text = (
                                f"{active_drop.name} ({active_drop.campaign.game}, "
                                f"{active_drop.current_minutes}/{active_drop.required_minutes})"
                            )
                        logger.log(CALL, f"Drop progress from active search: {drop_text}")
                        handled = True
                    else:
                        logger.log(CALL, "No active drop could be determined")

    @task_wrapper(critical=True)
    async def _maintenance_task(self) -> None:
        now = datetime.now(timezone.utc)
        next_period = now + timedelta(hours=1)
        while True:
            # exit if there's no need to repeat the loop
            now = datetime.now(timezone.utc)
            if now >= next_period:
                break
            next_trigger = next_period
            while self._mnt_triggers and self._mnt_triggers[0] <= next_trigger:
                next_trigger = self._mnt_triggers.popleft()
            trigger_type: str = "Reload" if next_trigger == next_period else "Cleanup"
            logger.log(
                CALL,
                (
                    "Maintenance task waiting until: "
                    f"{next_trigger.astimezone().strftime('%X')} ({trigger_type})"
                )
            )
            await asyncio.sleep((next_trigger - now).total_seconds())
            # exit after waiting, before the actions
            now = datetime.now(timezone.utc)
            if now >= next_period:
                break
            if next_trigger != next_period:
                logger.log(CALL, "Maintenance task requests channels cleanup")
                self.change_state(State.CHANNELS_CLEANUP)
        # this triggers a restart of this task every (up to) 60 minutes
        logger.log(CALL, "Maintenance task requests a reload")
        self.change_state(State.INVENTORY_FETCH)

    async def _start_frontend(self) -> None:
        start_result = self.gui.start()
        if inspect.isawaitable(start_result):
            await start_result
        wait_until_ready = getattr(self.gui, "wait_until_ready", None)
        if wait_until_ready is not None:
            ready_result = wait_until_ready()
            if inspect.isawaitable(ready_result):
                await ready_result

    def can_watch(self, channel: Channel) -> bool:
        """
        Determines if the given channel qualifies as a watching candidate.
        """
        # exit early if stream is offline
        if not channel.online:
            return False
        for campaign in self.inventory:
            if (
                campaign.can_earn(channel)  # let the campaign do the "special games" check
                and (
                    # limit watching to the games the user wants
                    channel.game is not None
                    and (channel.drops_enabled or not campaign.requires_drops_enabled)
                    and channel.game in self.wanted_games
                    # let the campaign ignore all channel-related checks
                    or campaign.game.is_special()
                )
            ):
                return True
        return False

    def can_idle_watch(self, channel: Channel) -> bool:
        return (
            getattr(self.settings, "idle_streamer_watch", True)
            and channel.online
            and channel._login.lower() in self.settings.streamers
        )

    def should_idle_switch(self, channel: Channel) -> bool:
        if not self.can_idle_watch(channel):
            return False
        watching = self.watching_channel.get_with_default(None)
        if watching is not None and self.can_watch(watching):
            return False
        if watching is None or not self.can_idle_watch(watching):
            return True
        return self.get_priority(channel) < self.get_priority(watching)

    def _idle_campaign_summary(self) -> str | None:
        if not logger.isEnabledFor(logging.INFO):
            return None
        next_hour = datetime.now(timezone.utc) + timedelta(hours=1)
        earnable = [
            campaign.game.name
            for campaign in self.inventory
            if campaign.can_earn_within(next_hour)
        ]
        priority = list(self.settings.priority)
        exclude = sorted(self.settings.exclude)
        wanted = [game.name for game in self.wanted_games]
        return (
            "Idle details: "
            f"wanted={wanted or '-'}, "
            f"earnable={earnable[:6] or '-'}, "
            f"priority={priority[:6] or '-'}, "
            f"exclude={exclude[:6] or '-'}"
        )

    def _idle_channel_summary(self) -> str | None:
        if not logger.isEnabledFor(logging.INFO):
            return None
        channels = list(self.channels.values())
        online = [channel for channel in channels if channel.online]
        drops_enabled = [channel for channel in online if channel.drops_enabled]
        watchable = [channel for channel in online if self.can_watch(channel)]
        wanted = [game.name for game in self.wanted_games]
        online_names = [channel.name for channel in online[:6]]
        return (
            "Idle details: "
            f"wanted={wanted or '-'}, "
            f"channels={len(channels)}, "
            f"online={len(online)} {online_names or '-'}, "
            f"drops_enabled={len(drops_enabled)}, "
            f"watchable={len(watchable)}"
        )

    def should_switch(self, channel: Channel) -> bool:
        """
        Determines if the given channel qualifies as a switch candidate.
        """
        if not self.can_watch(channel):
            return False
        watching_channel = self.watching_channel.get_with_default(None)
        if watching_channel is None or not self.can_watch(watching_channel):
            return True
        channel_order = self.get_priority(channel)
        watching_order = self.get_priority(watching_channel)
        return (
            # this channel's game is higher order than the watching one's
            channel_order < watching_order
            or channel_order == watching_order  # or the order is the same
            # and this channel is ACL-based and the watching channel isn't
            and channel.acl_based > watching_channel.acl_based
        )

    def watch(self, channel: Channel, *, update_status: bool = True):
        self.gui.tray.change_icon("active")
        self.gui.channels.set_watching(channel)
        self.watching_channel.set(channel)
        if update_status:
            status_text = _("status", "watching").format(channel=channel.name)
            self.print(status_text)
            self.gui.status.update(status_text)

    def stop_watching(self):
        self.gui.clear_drop()
        self.watching_channel.clear()
        self.gui.channels.clear_watching()

    def restart_watching(self):
        self.gui.progress.stop_timer()
        self._watching_restart.set()

    @task_wrapper
    async def process_stream_state(self, channel_id: int, message: JsonType):
        msg_type = message["type"]
        channel = self.channels.get(channel_id)
        if channel is None:
            logger.error(f"Stream state change for a non-existing channel: {channel_id}")
            return
        if msg_type == "viewcount":
            if not channel.online:
                # if it's not online for some reason, set it so
                channel.check_online()
            else:
                viewers = message["viewers"]
                channel.viewers = viewers
                channel.display()
                # logger.debug(f"{channel.name} viewers: {viewers}")
        elif msg_type == "stream-down":
            channel.set_offline()
        elif msg_type == "stream-up":
            channel.check_online()
        elif msg_type == "commercial":
            # skip these
            pass
        else:
            logger.warning(f"Unknown stream state: {msg_type}")

    @task_wrapper
    async def process_stream_update(self, channel_id: int, message: JsonType):
        # message = {
        #     "channel_id": "12345678",
        #     "type": "broadcast_settings_update",
        #     "channel": "channel._login",
        #     "old_status": "Old title",
        #     "status": "New title",
        #     "old_game": "Old game name",
        #     "game": "New game name",
        #     "old_game_id": 123456,
        #     "game_id": 123456
        # }
        channel = self.channels.get(channel_id)
        if channel is None:
            logger.error(f"Broadcast settings update for a non-existing channel: {channel_id}")
            return
        if message["old_game"] != message["game"]:
            game_change = f", game changed: {message['old_game']} -> {message['game']}"
        else:
            game_change = ''
        logger.log(CALL, f"Channel update from websocket: {channel.name}{game_change}")
        # There's no information about channel tags here, but this event is triggered
        # when the tags change. We can use this to just update the stream data after the change.
        # Use 'check_online' to introduce a delay, allowing for multiple title and tags
        # changes before we update. This eventually calls 'on_channel_update' below.
        channel.check_online()

    def on_channel_update(
        self, channel: Channel, stream_before: Stream | None, stream_after: Stream | None
    ):
        """
        Called by a Channel when it's status is updated (ONLINE, OFFLINE, title/tags change).

        NOTE: 'stream_before' gets dealocated once this function finishes.
        """
        if stream_before is None:
            if stream_after is not None:
                # Channel going ONLINE
                if self.should_switch(channel) or self.should_idle_switch(channel):
                    # we can watch the channel, and we should
                    self.print(_("status", "goes_online").format(channel=channel.name))
                    self.watch(channel)
                else:
                    logger.info(f"{channel.name} goes ONLINE")
            else:
                # Channel was OFFLINE and stays that way
                logger.log(CALL, f"{channel.name} stays OFFLINE")
        else:
            watching_channel = self.watching_channel.get_with_default(None)
            # check if the watching channel was the one updated
            if watching_channel is not None and watching_channel == channel:
                # NOTE: In these cases, channel was the watching channel
                can_watch = self.can_watch(channel)
                eligibility_changed = (
                    stream_after is None
                    or stream_before.game != stream_after.game
                    or stream_before.drops_enabled != stream_after.drops_enabled
                )
                if not can_watch and (
                    not self.can_idle_watch(channel) or eligibility_changed
                ):
                    # we can't watch it anymore
                    if stream_after is None:
                        # Channel going OFFLINE
                        self.print(_("status", "goes_offline").format(channel=channel.name))
                    else:
                        # Channel stays ONLINE, but we can't watch it anymore
                        logger.info(
                            f"{channel.name} status has been updated, switching... "
                            f"(🎁: {stream_before.drops_enabled and '✔' or '❌'} -> "
                            f"{stream_after.drops_enabled and '✔' or '❌'})"
                        )
                    self.change_state(
                        State.INVENTORY_FETCH if self.badge_farming else State.CHANNEL_SWITCH
                    )
                else:
                    # Channel stays ONLINE, and either drop or idle watching still applies.
                    pass
            # NOTE: In these cases, it wasn't the watching channel
            elif stream_after is None:
                logger.info(f"{channel.name} goes OFFLINE")
            else:
                # Channel stays ONLINE, but has been updated
                logger.info(
                    f"{channel.name} status has been updated "
                    f"(🎁: {stream_before.drops_enabled and '✔' or '❌'} -> "
                    f"{stream_after.drops_enabled and '✔' or '❌'})"
                )
                if self.should_switch(channel):
                    # ... and we should watch it
                    self.watch(channel)
        channel.display()
        predictions = getattr(self, "predictions", None)
        if predictions is not None:
            predictions.register_channels(list(self.channels.values()))

    @task_wrapper
    async def process_drops(self, user_id: int, message: JsonType):
        # Message examples:
        # {"type": "drop-progress", data: {"current_progress_min": 3, "required_progress_min": 10}}
        # {"type": "drop-claim", data: {"drop_instance_id": ...}}
        msg_type: str = message["type"]
        if msg_type not in ("drop-progress", "drop-claim"):
            return
        drop_id: str = message["data"]["drop_id"]
        drop: TimedDrop | None = self._drops.get(drop_id)
        watching_channel: Channel | None = self.watching_channel.get_with_default(None)
        if msg_type == "drop-claim":
            if drop is None:
                logger.error(
                    f"Received a drop claim ID for a non-existing drop: {drop_id}\n"
                    f"Drop claim ID: {message['data']['drop_instance_id']}"
                )
                return
            drop.update_claim(message["data"]["drop_instance_id"])
            campaign = drop.campaign
            await drop.claim()
            drop.display()
            # About 4-20s after claiming the drop, next drop can be started
            # by re-sending the watch payload. We can test for it by fetching the current drop
            # via GQL, and then comparing drop IDs.
            await asyncio.sleep(4)
            if watching_channel is not None:
                for attempt in range(8):
                    context = await self.gql_request(
                        GQL_QUERIES["CurrentDrop"].with_variables(
                            {"channelID": str(watching_channel.id)}
                        )
                    )
                    drop_data: JsonType | None = (
                        context["data"]["currentUser"]["dropCurrentSession"]
                    )
                    if drop_data is None or drop_data["dropID"] != drop.id:
                        break
                    await asyncio.sleep(2)
            if campaign.can_earn(watching_channel):
                self.restart_watching()
            else:
                self.change_state(State.INVENTORY_FETCH)
            return
        assert msg_type == "drop-progress"
        if drop is not None:
            drop_text = (
                f"{drop.name} ({drop.campaign.game}, "
                f"{message['data']['current_progress_min']}/"
                f"{message['data']['required_progress_min']})"
            )
        else:
            drop_text = "<Unknown>"
        logger.log(CALL, f"Drop update from websocket: {drop_text}")
        if drop is not None and drop.can_earn(self.watching_channel.get_with_default(None)):
            # the received payload is for the drop we expected
            drop.update_minutes(message["data"]["current_progress_min"])

    @task_wrapper
    async def process_notifications(self, user_id: int, message: JsonType):
        if message["type"] == "create-notification":
            data: JsonType = message["data"]["notification"]
            notification_type = str(data.get("type") or "")
            if notification_type in (
                "user_drop_reward_reminder_notification",  # drop confirmation
                "quests_viewer_reward_campaign_earned_emote",  # emote confirmation
                # Badge completion is confirmed from watch progress until Twitch exposes
                # a stable badge notification shape.
            ) or notification_type.startswith("quests_viewer_reward_campaign_earned_"):
                self.change_state(State.INVENTORY_FETCH)
                try:
                    await self.gql_request(
                        GQL_QUERIES["NotificationsDelete"].with_variables(
                            {"input": {"id": data["id"]}}
                        )
                    )
                except GQLException as exc:
                    errors = exc.args[0] if exc.args else []
                    if not (
                        isinstance(errors, list)
                        and any(
                            isinstance(error, dict)
                            and error.get("message") == "notification not found"
                            and error.get("path") == ["deleteNotification"]
                            for error in errors
                        )
                    ):
                        raise
                    logger.log(CALL, f"Notification already deleted: {data['id']}")

    async def get_auth(self) -> _AuthState:
        await self._auth_state.validate()
        return self._auth_state

    @asynccontextmanager
    async def request(
        self, method: str, url: URL | str, *, invalidate_after: datetime | None = None, **kwargs
    ) -> abc.AsyncIterator[aiohttp.ClientResponse]:
        session = await self.get_session()
        method = method.upper()
        if self.settings.proxy and "proxy" not in kwargs:
            kwargs["proxy"] = self.settings.proxy
        logger.debug(f"Request: ({method=}, {url=}, {kwargs=})")
        session_timeout = timedelta(seconds=session.timeout.total or 0)
        backoff = ExponentialBackoff(maximum=3*60)
        for delay in backoff:
            if self.gui.close_requested:
                raise ExitRequest()
            elif (
                invalidate_after is not None
                # account for the expiration landing during the request
                and datetime.now(timezone.utc) >= (invalidate_after - session_timeout)
            ):
                raise RequestInvalid()
            try:
                response: aiohttp.ClientResponse | None = None
                response = await self.gui.coro_unless_closed(
                    session.request(method, url, **kwargs)
                )
                assert response is not None
                logger.debug(f"Response: {response.status}: {response}")
                if response.status < 500:
                    # pre-read the response to avoid getting errors outside of the context manager
                    raw_response = await response.read()  # noqa
                    yield response
                    return
                self.print(_("error", "site_down").format(seconds=round(delay)))
            except aiohttp.ClientConnectorCertificateError:
                # for a case where SSL verification fails
                raise
            except (
                aiohttp.ClientConnectionError, asyncio.TimeoutError, aiohttp.ClientPayloadError
            ):
                # connection problems, retry
                if backoff.steps > 1:
                    # just so that quick retries that sometimes happen, aren't shown
                    self.print(
                        _("error", "no_connection").format(seconds=round(delay), url=str(url))
                    )
            finally:
                if response is not None:
                    response.release()
            with suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self.gui.wait_until_closed(), timeout=delay)

    @overload
    async def gql_request(self, ops: GQLOperation) -> JsonType:
        ...

    @overload
    async def gql_request(self, ops: list[GQLOperation]) -> list[JsonType]:
        ...

    async def gql_request(
        self, ops: GQLOperation | list[GQLOperation]
    ) -> JsonType | list[JsonType]:
        gql_logger.debug(f"GQL Request: {ops}")
        backoff = ExponentialBackoff(maximum=60)
        # Use a flag to retry the request a single time, if a specific set of errors is encountered
        single_retry: bool = True
        integrity_retry: bool = True
        persisted_query_since: float | None = None
        persisted_query_warned = False
        for delay in backoff:
            async with self._qgl_limiter:
                auth_state = await self.get_auth()
                if hasattr(auth_state, "get_integrity_token"):
                    await auth_state.get_integrity_token()
                headers = auth_state.headers(
                    user_agent=getattr(auth_state, "integrity_user_agent", None)
                    or self._client_type.USER_AGENT,
                    gql=True,
                )
                if persisted_query_since is not None:
                    headers["Connection"] = "close"
                async with self.request(
                    "POST",
                    "https://gql.twitch.tv/gql",
                    json=ops,
                    headers=headers,
                ) as response:
                    response_json: JsonType | list[JsonType] = await response.json()
            gql_logger.debug(f"GQL Response: {response_json}")
            orig_response = response_json
            if isinstance(response_json, list):
                response_list = response_json
            else:
                response_list = [response_json]
            force_retry: bool = False
            for response_json in response_list:
                # GQL error handling
                if "errors" in response_json:
                    for error_dict in response_json["errors"]:
                        if "message" in error_dict:
                            if (
                                single_retry
                                and error_dict["message"] == "service error"
                            ):
                                logger.error(
                                    f"Retrying a {error_dict['message']} for "
                                    f"{response_json['extensions']['operationName']}"
                                )
                                single_retry = False
                                if delay < 5:
                                    # overwrite the delay if too short
                                    delay = 5
                                force_retry = True
                                break
                            elif (
                                error_dict.get("message") == "failed integrity check"
                                or error_dict.get("extensions", {}).get("code") == "IntegrityCheckFailed"
                            ):
                                if integrity_retry:
                                    logger.warning(
                                        "Twitch integrity check failed; refreshing Client-Integrity token"
                                    )
                                    integrity_retry = False
                                    if hasattr(auth_state, "get_integrity_token"):
                                        await auth_state.get_integrity_token(force_refresh=True)
                                    if delay < 2:
                                        delay = 2
                                    force_retry = True
                                    break
                                raise GQLException(response_json["errors"])
                            elif error_dict["message"] == "PersistedQueryNotFound":
                                operation = response_json.get("extensions", {}).get(
                                    "operationName", "unknown operation"
                                )
                                logger.error(f"Retrying a PersistedQueryNotFound for {operation}")
                                if persisted_query_since is None:
                                    persisted_query_since = time()
                                if (
                                    not persisted_query_warned
                                    and time() - persisted_query_since
                                    >= PERSISTED_QUERY_WARNING_AFTER
                                ):
                                    self.print(
                                        f"Twitch still rejects persisted query {operation} after "
                                        "15 minutes. DropForge may require an update; retrying "
                                        "automatically."
                                    )
                                    persisted_query_warned = True
                                delay = max(delay, 5)
                                force_retry = True
                                break
                            elif (
                                error_dict["message"].startswith("Unauthorized")
                                or error_dict.get("extensions", {}).get("code")
                                in {"UNAUTHORIZED", "Unauthorized"}
                            ):
                                logger.warning("Twitch rejected the saved authorization; login is required")
                                auth_state.invalidate(delete_cookies=True)
                                raise ReloadRequest()
                            elif error_dict["message"] == "server error":
                                # nullify the key the error path points to
                                data_dict: JsonType = response_json["data"]
                                path: list[str] = error_dict.get("path", [])
                                for key in path[:-1]:
                                    data_dict = data_dict[key]
                                data_dict[path[-1]] = None
                                break
                            elif (
                                error_dict["message"] in (
                                    "service timeout",
                                    "request cancelled",
                                    "service unavailable",
                                    "context deadline exceeded",
                                )
                            ):
                                force_retry = True
                                break
                    else:
                        raise GQLException(response_json['errors'])
                # Other error handling
                elif "error" in response_json:
                    raise GQLException(
                        f"{response_json['error']}: {response_json['message']}"
                    )
                if force_retry:
                    break
            else:
                return orig_response
            await asyncio.sleep(delay)
        raise RuntimeError("Retry loop was broken")

    def _merge_data(self, primary_data: JsonType, secondary_data: JsonType) -> JsonType:
        merged = {}
        for key in set(chain(primary_data.keys(), secondary_data.keys())):
            in_primary = key in primary_data
            if in_primary and key in secondary_data:
                vp = primary_data[key]
                vs = secondary_data[key]
                if not isinstance(vp, type(vs)) or not isinstance(vs, type(vp)):
                    raise MinerException("Inconsistent merge data")
                if isinstance(vp, dict):  # both are dicts
                    merged[key] = self._merge_data(vp, vs)
                else:
                    # use primary value
                    merged[key] = vp
            elif in_primary:
                merged[key] = primary_data[key]
            else:  # in campaigns only
                merged[key] = secondary_data[key]
        return merged

    async def fetch_campaigns(
        self, campaigns_chunk: list[tuple[str, JsonType]]
    ) -> dict[str, JsonType]:
        campaign_ids: dict[str, JsonType] = dict(campaigns_chunk)
        auth_state = await self.get_auth()
        response_list: list[JsonType] = await self.gql_request(
            [
                GQL_QUERIES["CampaignDetails"].with_variables(
                    {"channelLogin": str(auth_state.user_id), "dropID": cid}
                )
                for cid in campaign_ids
            ]
        )
        fetched_data: dict[str, JsonType] = {
            (campaign_data := response_json["data"]["user"]["dropCampaign"])["id"]: campaign_data
            for response_json in response_list
        }
        return self._merge_data(campaign_ids, fetched_data)

    async def fetch_inventory(self) -> None:
        status_update = self.gui.status.update
        status_update(_("gui", "status", "fetching_inventory"))
        # fetch in-progress campaigns (inventory)
        response = await self.gql_request(GQL_QUERIES["Inventory"])
        inventory: JsonType = (
            (response.get("data", {}) or {}).get("currentUser", {}) or {}
        ).get("inventory") or {}
        ongoing_campaigns: list[JsonType] = inventory.get("dropCampaignsInProgress") or []
        # this contains claimed benefit edge IDs, not drop IDs
        game_event_drops: list[JsonType] = inventory.get("gameEventDrops") or []
        claimed_benefits: dict[str, datetime] = {
            b["id"]: timestamp(b["lastAwardedAt"])
            for b in game_event_drops
            if (
                isinstance(b, dict)
                and b.get("id")
                and isinstance(b.get("lastAwardedAt"), str)
                and b["lastAwardedAt"].strip()
            )
        }
        inventory_data: dict[str, JsonType] = {
            c["id"]: c for c in ongoing_campaigns if isinstance(c, dict) and "id" in c
        }
        # fetch general available campaigns data (campaigns)
        response = await self.gql_request(GQL_QUERIES["Campaigns"])
        available_list: list[JsonType] = (
            (response.get("data", {}) or {}).get("currentUser", {}) or {}
        ).get("dropCampaigns") or []
        applicable_statuses = ("ACTIVE", "UPCOMING")
        available_campaigns: dict[str, JsonType] = {
            c["id"]: c
            for c in available_list
            if isinstance(c, dict) and c.get("status") in applicable_statuses  # that are currently not expired
        }
        # fetch detailed data for each campaign, in chunks
        status_update(_("gui", "status", "fetching_campaigns"))
        fetch_campaigns_tasks: list[asyncio.Task[Any]] = [
            asyncio.create_task(self.fetch_campaigns(campaigns_chunk))
            for campaigns_chunk in chunk(available_campaigns.items(), 20)
        ]
        try:
            for coro in asyncio.as_completed(fetch_campaigns_tasks):
                chunk_campaigns_data = await coro
                # merge the inventory and campaigns datas together
                inventory_data = self._merge_data(inventory_data, chunk_campaigns_data)
        except Exception:
            # asyncio.as_completed doesn't cancel tasks on errors
            for task in fetch_campaigns_tasks:
                task.cancel()
            raise
        # filter out invalid campaigns
        for campaign_id in list(inventory_data.keys()):
            if inventory_data[campaign_id]["game"] is None:
                del inventory_data[campaign_id]

        if self.settings.dump:
            # dump the campaigns data to the dump file
            with open(DUMP_PATH, 'a', encoding="utf8") as file:
                # we need to pre-process the inventory dump a little
                dump_data: JsonType = deepcopy(inventory_data)
                for campaign_data in dump_data.values():
                    # replace ACL lists with a simple text description
                    if (
                        campaign_data["allow"]
                        and campaign_data["allow"].get("isEnabled", True)
                        and campaign_data["allow"]["channels"]
                    ):
                        # simply count the channels included in the ACL
                        campaign_data["allow"]["channels"] = (
                            f"{len(campaign_data['allow']['channels'])} channels"
                        )
                    # replace drop instance IDs, so they don't include user IDs
                    for drop_data in campaign_data["timeBasedDrops"]:
                        if "self" in drop_data and drop_data["self"]["dropInstanceID"]:
                            drop_data["self"]["dropInstanceID"] = "..."
                json.dump(dump_data, file, indent=4, sort_keys=True)
                file.write("\n\n")  # add 2x new line spacer
                json.dump(inventory["gameEventDrops"], file, indent=4, sort_keys=True, default=str)

        # use the merged data to create campaign objects
        campaigns: list[DropsCampaign] = [
            DropsCampaign(self, campaign_data, claimed_benefits)
            for campaign_data in inventory_data.values()
        ]
        if getattr(self.settings, "auto_farm_badges", False):
            try:
                open_rewards = await fetch_open_rewards(self)
            except (GQLException, MinerException, ValueError, KeyError, TypeError) as exc:
                logger.warning("Open Reward Campaign discovery failed: %s", exc)
            else:
                campaigns.extend(open_rewards)
                if open_rewards:
                    self.print(f"Loaded {len(open_rewards)} Open Reward watch campaign(s).")
        campaigns.sort(key=lambda c: c.active, reverse=True)
        campaigns.sort(key=lambda c: c.upcoming and c.starts_at or c.ends_at)
        campaigns.sort(key=lambda c: c.eligible, reverse=True)

        self._drops.clear()
        self.gui.inv.clear()
        self.inventory.clear()
        self._mnt_triggers.clear()
        switch_triggers: set[datetime] = set()
        next_hour = datetime.now(timezone.utc) + timedelta(hours=1)
        # add the campaigns to the internal inventory
        for campaign in campaigns:
            self._drops.update({drop.id: drop for drop in campaign.drops})
            if campaign.can_earn_within(next_hour):
                switch_triggers.update(campaign.time_triggers)
            self.inventory.append(campaign)
            self._campaigns[campaign.id] = campaign
        # concurrently add the campaigns into the GUI
        # NOTE: this fetches pictures from the CDN, so might be slow without a cache
        status_update(
            _("gui", "status", "adding_campaigns").format(counter=f"(0/{len(campaigns)})")
        )
        add_campaign_tasks: list[asyncio.Task[None]] = [
            asyncio.create_task(self.gui.inv.add_campaign(campaign))
            for campaign in campaigns
        ]
        try:
            for i, coro in enumerate(asyncio.as_completed(add_campaign_tasks), start=1):
                await coro
                status_update(
                    _("gui", "status", "adding_campaigns").format(
                        counter=f"({i}/{len(campaigns)})"
                    )
                )
                # this is needed here explicitly, because cache reads from disk don't raise this
                if self.gui.close_requested:
                    raise ExitRequest()
        except Exception:
            # asyncio.as_completed doesn't cancel tasks on errors
            for task in add_campaign_tasks:
                task.cancel()
            raise
        self._mnt_triggers.extend(sorted(switch_triggers))
        # trim out all triggers that we're already past
        now = datetime.now(timezone.utc)
        while self._mnt_triggers and self._mnt_triggers[0] <= now:
            self._mnt_triggers.popleft()
        # NOTE: maintenance task is restarted at the end of each inventory fetch
        if self._mnt_task is not None and not self._mnt_task.done():
            self._mnt_task.cancel()
        self._mnt_task = asyncio.create_task(self._maintenance_task())

    def get_active_campaign(self, channel: Channel | None = None) -> DropsCampaign | None:
        if not self.wanted_games:
            return None
        watching_channel = self.watching_channel.get_with_default(channel)
        if watching_channel is None:
            # if we aren't watching anything, we can't earn any drops
            return None
        campaigns: list[DropsCampaign] = []
        for campaign in self.inventory:
            if campaign.can_earn(watching_channel):
                campaigns.append(campaign)
        if campaigns:
            campaigns.sort(key=lambda c: c.remaining_minutes)
            return campaigns[0]
        return None

    async def get_live_streams(
        self, game: Game, *, limit: int = 20, drops_enabled: bool = True
    ) -> list[Channel]:
        filters: list[str] = []
        if drops_enabled:
            filters.append("DROPS_ENABLED")
        try:
            response = await self.gql_request(
                GQL_QUERIES["GameDirectory"].with_variables({
                    "limit": limit,
                    "slug": game.slug,
                    "options": {
                        "includeRestricted": ["SUB_ONLY_LIVE"],
                        "systemFilters": filters,
                    },
                })
            )
        except GQLException as exc:
            raise MinerException(f"Game: {game.slug}") from exc
        if "game" in response["data"]:
            return [
                Channel.from_directory(
                    self, stream_channel_data["node"], drops_enabled=drops_enabled
                )
                for stream_channel_data in response["data"]["game"]["streams"]["edges"]
                if stream_channel_data["node"]["broadcaster"] is not None
            ]
        return []

    async def claim_points(self, channel_id: str | int, claim_id: str) -> None:
        await self.gql_request(
            GQL_QUERIES["ClaimCommunityPoints"].with_variables({
                "input": {"channelID": str(channel_id), "claimID": claim_id}
            })
        )

    async def get_streamer_channels(self) -> set[Channel]:
        operations = [
            GQL_QUERIES["GetStreamInfo"].with_variables({"channel": login})
            for login in self.settings.streamers
        ]
        channels: set[Channel] = set()
        for operation_chunk in chunk(operations, 20):
            responses = await self.gql_request(operation_chunk)
            for response in responses:
                data = response.get("data", {}).get("user")
                if data is not None:
                    channels.add(
                        Channel(
                            self,
                            id=data["id"],
                            login=data["login"],
                            display_name=data.get("displayName"),
                        )
                    )
        await self.bulk_check_online(channels)
        return channels

    async def bulk_check_online(
        self, channels: abc.Iterable[Channel], *, check_available: bool = False
    ):
        """
        Utilize batch GQL requests to check ONLINE status for a lot of channels at once.
        Also handles the drops_enabled check (if enabled).
        """
        acl_streams_map: dict[int, JsonType] = {}
        stream_gql_ops: list[GQLOperation] = [channel.stream_gql for channel in channels]
        if not stream_gql_ops:
            # shortcut for nothing to process
            # NOTE: Have to do this here, becase "channels" can be any iterable
            return
        stream_gql_tasks: list[asyncio.Task[list[JsonType]]] = [
            asyncio.create_task(self.gql_request(stream_gql_chunk))
            for stream_gql_chunk in chunk(stream_gql_ops, 20)
        ]
        try:
            for coro in asyncio.as_completed(stream_gql_tasks):
                response_list: list[JsonType] = await coro
                for response_json in response_list:
                    channel_data: JsonType = response_json["data"]["user"]
                    if channel_data is not None:
                        acl_streams_map[int(channel_data["id"])] = channel_data
        except Exception:
            # asyncio.as_completed doesn't cancel tasks on errors
            for task in stream_gql_tasks:
                task.cancel()
            raise
        # for all channels with an active stream, check the available drops as well
        acl_available_drops_map: dict[int, list[JsonType]] = {}
        if self.settings.available_drops_check or check_available:
            available_gql_ops: list[GQLOperation] = [
                GQL_QUERIES["AvailableDrops"].with_variables({"channelID": str(channel_id)})
                for channel_id, channel_data in acl_streams_map.items()
                if channel_data["stream"] is not None  # only do this for ONLINE channels
            ]
            available_gql_tasks: list[asyncio.Task[list[JsonType]]] = [
                asyncio.create_task(self.gql_request(available_gql_chunk))
                for available_gql_chunk in chunk(available_gql_ops, 20)
            ]
            try:
                for coro in asyncio.as_completed(available_gql_tasks):
                    response_list = await coro
                    for response_json in response_list:
                        available_info: JsonType = response_json["data"]["channel"]
                        acl_available_drops_map[int(available_info["id"])] = (
                            available_info["viewerDropCampaigns"] or []
                        )
            except Exception:
                # asyncio.as_completed doesn't cancel tasks on errors
                for task in available_gql_tasks:
                    task.cancel()
                raise
        for channel in channels:
            channel_id = channel.id
            if channel_id not in acl_streams_map:
                continue
            channel_data = acl_streams_map[channel_id]
            if channel_data["stream"] is None:
                continue
            available_drops: list[JsonType] = acl_available_drops_map.get(channel_id, [])
            channel.external_update(channel_data, available_drops)
