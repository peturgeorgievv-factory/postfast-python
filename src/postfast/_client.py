"""The client. Thin on purpose: it does the parts that are easy to get wrong (the key, waiting on
rate limits, uploads, pages, times) and passes everything else through under the API's own names,
so a new endpoint or field needs no new release."""

from __future__ import annotations

import io
import json as jsonlib
import mimetypes
import os
import platform
import re
import shutil
import tempfile
import time
from datetime import datetime, timezone
from typing import Any, BinaryIO, Dict, Iterable, Iterator, List, Mapping, Optional, Union, cast
from urllib.parse import urlsplit

import requests

from ._version import __version__

BASE_URL = "https://api.postfa.st"
USER_AGENT = f"postfast-python/{__version__} (Python {platform.python_version()})"

NO_KEY = (
    "No PostFast API key. Set the POSTFAST_API_KEY environment variable or pass the key to PostFast(). "
    "To get one, open API in PostFast's sidebar and click Generate API Key. "
    "New to PostFast? Start the 7-day free trial at https://app.postfa.st"
)

# The types PostFast takes. Written out because the system's own list differs from machine to machine.
CONTENT_TYPES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".mp4": "video/mp4",
    ".mov": "video/quicktime",
    ".webm": "video/webm",
    ".srt": "application/x-subrip",
    ".vtt": "text/vtt",
    ".pdf": "application/pdf",
    ".doc": "application/msword",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".ppt": "application/vnd.ms-powerpoint",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
}

MAYBE = "It may have worked, so check before you send it again."

NO_ZONE = (
    "The time has no time zone. Use datetime.now(timezone.utc) + timedelta(hours=1), "
    "or your_time.astimezone() for a time on this computer's clock."
)

# Where the key may be sent: PostFast over https, or a test server on this computer.
ADDRESS = re.compile(r"https://[A-Za-z0-9.-]+(:\d+)?|http://(localhost|127\.0\.0\.1)(:\d+)?")

# The filters of GET /social-posts. The API ignores a name it doesn't know and answers with every post, so a
# misspelled one has to stop here.
FILTERS = ("ids", "socialMediaIds", "platforms", "statuses", "from_", "from", "to", "limit")

#: How often a request is sent again after a rate limit or, where that is safe, a failed connection.
RETRIES = 2

Media = Dict[str, Any]
File = Union[str, "os.PathLike[str]", BinaryIO]


class PostFastError(Exception):
    """PostFast refused a request, or could not be reached.

    status: the HTTP status, or None when no answer came back.
    message: the API's message. Often a code to branch on, such as "subscription.required".
    description: the reason in a sentence, when the API gives one.
    body: the whole answer, decoded.
    """

    def __init__(
        self,
        message: str,
        *,
        status: Optional[int] = None,
        description: Optional[str] = None,
        body: Any = None,
    ) -> None:
        self.status = status
        self.message = message
        self.description = description
        self.body = body
        text = f"{status} {message}" if status else message
        super().__init__(f"{text}: {description}" if description else text)


class RateLimitError(PostFastError):
    """Too many requests to one endpoint. retry_after: the seconds until it takes requests again."""

    retry_after: Optional[int] = None


class PostFast:
    """A connection to one PostFast workspace, the one the API key belongs to.

    api_key: the workspace's key. Without it, the POSTFAST_API_KEY environment variable is read.
    timeout: seconds to wait for an answer.
    max_wait: the longest wait, in seconds, for a rate limit to clear before the request is sent again.
        A longer one raises RateLimitError at once. 0 never waits.
    base_url: for tests.
    """

    def __init__(
        self,
        api_key: Optional[str] = None,
        *,
        timeout: float = 30,
        max_wait: float = 60,
        base_url: str = BASE_URL,
    ) -> None:
        key = (os.environ.get("POSTFAST_API_KEY", "") if api_key is None else api_key).strip()
        if not key:
            raise ValueError(NO_KEY)
        if not key.isascii() or not key.isprintable() or " " in key:
            raise ValueError("The PostFast API key holds a character that doesn't belong in it. Copy it again.")
        base_url = base_url.rstrip("/")
        if not ADDRESS.fullmatch(base_url):
            raise ValueError("base_url takes a plain https address, because the API key is sent to it")
        self._key = key
        self._base_url = base_url
        self._timeout = timeout
        self._max_wait = max_wait
        self._session = requests.Session()

    def __repr__(self) -> str:
        return f"PostFast({self._base_url})"  # never the key

    # ---- the four things most scripts do ----

    def accounts(self) -> List[Dict[str, Any]]:
        """The social accounts connected to the workspace. Post to one with its "id"."""
        return cast(List[Dict[str, Any]], self.get("/social-media/my-social-accounts"))

    def upload(self, file: File, *, content_type: Optional[str] = None) -> Media:
        """Upload a file and get back what a post needs to carry it: {"key": ..., "type": ...}.

        file: a path, or a file opened in binary mode.
        content_type: only for a file whose name doesn't say what it is.

        Pictures and videos go into create_post(media=[...]). For a LinkedIn document use the key in
        controls={"linkedinAttachmentKey": ...}, for YouTube captions in controls={"youtubeCaptionKey": ...}.
        """
        if isinstance(file, (str, os.PathLike)):
            with open(file, "rb") as handle:
                return self._upload(handle, os.fspath(file), content_type)
        return self._upload(file, str(getattr(file, "name", "")), content_type)

    def create_post(
        self,
        account_ids: Union[str, Iterable[str]],
        content: str = "",
        *,
        media: Iterable[Mapping[str, Any]] = (),
        scheduled_at: Union[datetime, str, None] = None,
        draft: bool = False,
        first_comment: Optional[str] = None,
        needs_approval: bool = False,
        controls: Optional[Mapping[str, Any]] = None,
    ) -> Any:
        """Schedule one post on one or more accounts, or save it as a draft.

        account_ids: one id from accounts(), or up to 15 to send the same post to each of them.
        media: what upload() returned, in the order the post shows it.
        scheduled_at: a datetime with a time zone, or an ISO 8601 text. To post right away, give a time
            a minute or two ahead.
        needs_approval: hold the post until someone approves it in PostFast.
        controls: settings for a network, by the names in https://postfa.st/docs, for example
            {"instagramPublishType": "REEL"}. They count for every account in the call.

        Returns the new posts' ids, one for each account: {"postIds": [...]}.

        If the connection breaks before the answer, nothing is sent again by itself. Look at posts()
        first, because the post may be there.
        """
        if scheduled_at is None and not draft:
            raise ValueError("Give scheduled_at, or draft=True to save the post as a draft")
        if isinstance(scheduled_at, str) and not re.search(r"(Z|[+-]\d\d:?\d\d)$", scheduled_at.strip(), re.I):
            raise ValueError(NO_ZONE)
        ids = [account_ids] if isinstance(account_ids, str) else list(account_ids)
        if not ids:
            raise ValueError("Give at least one account id. accounts() lists them.")
        items = _media_items(media)
        posts = []
        for account_id in ids:
            post: Dict[str, Any] = {"socialMediaId": account_id, "content": content}
            if items:
                post["mediaItems"] = items
            if scheduled_at is not None:
                post["scheduledAt"] = scheduled_at
            if first_comment is not None:
                post["firstComment"] = first_comment
            posts.append(post)
        body: Dict[str, Any] = {"posts": posts, "status": "DRAFT" if draft else "SCHEDULED"}
        if needs_approval:
            body["approvalStatus"] = "PENDING_APPROVAL"
        if controls:
            body["controls"] = dict(controls)
        answer = self.post("/social-posts", body)
        if not isinstance(answer, dict) or not answer.get("postIds"):
            raise PostFastError("The answer names no new posts", description=MAYBE, body=answer)
        return answer

    def posts(self, **filters: Any) -> Iterator[Dict[str, Any]]:
        """Every post that matches, one by one, however many pages they take.

        Filters carry the API's names: statuses, platforms, socialMediaIds, ids, from_, to, and limit
        for the size of a page (50 when you leave it out).
        ("from" is a word Python keeps for itself, so it takes an underscore.)

            for post in pf.posts(statuses="FAILED"):
                print(post["platform"], post["lastError"])

        Collect the posts first if you delete while you go: deleting moves later posts onto pages
        already read.
        """
        if "page" in filters:
            raise TypeError("posts() reads every page. For a single one use pf.get('/social-posts', page=0)")
        for name in filters:
            if name not in FILTERS:
                raise TypeError(f"posts() has no filter {name!r}. It takes {', '.join(FILTERS)}")
        filters.setdefault("limit", 50)
        return self._pages(filters)

    # ---- everything else: any path from https://postfa.st/docs ----

    def get(self, path: str, /, **params: Any) -> Any:
        """GET any path. Lists become "a,b", datetimes become UTC, None is left out, from_ is sent as from."""
        return self.request("GET", path, params=params)

    def post(self, path: str, json: Any = None) -> Any:
        """POST any path with a JSON body."""
        return self.request("POST", path, json=json)

    def patch(self, path: str, json: Any = None) -> Any:
        """PATCH any path with a JSON body. Only the fields you name change."""
        return self.request("PATCH", path, json=json)

    def delete(self, path: str) -> Any:
        """DELETE any path."""
        return self.request("DELETE", path)

    def request(self, method: str, path: str, *, params: Optional[Mapping[str, Any]] = None, json: Any = None) -> Any:
        """Send one request and return the decoded answer, or None when it has no body.

        A rate limit is waited out, up to max_wait seconds, because a refused request did nothing.
        After a broken connection or a server error only a GET is sent again: anything else may have
        worked, and sending it twice could post twice.
        """
        method = method.upper()
        if "://" in path:
            raise ValueError("Give a path such as '/social-posts', not a full address")
        url = f"{self._base_url}/{path.lstrip('/')}"
        headers = {"pf-api-key": self._key, "Accept": "application/json", "User-Agent": USER_AGENT}
        data: Optional[bytes] = None
        if json is not None:
            data = jsonlib.dumps(json, default=_plain, allow_nan=False).encode()
            headers["Content-Type"] = "application/json"
        query = _query(params or {})
        attempt = 0
        while True:
            again = attempt < RETRIES
            attempt += 1
            try:
                response = self._session.request(
                    method,
                    url,
                    params=query,
                    data=data,
                    headers=headers,
                    timeout=self._timeout,
                    allow_redirects=False,  # the key goes to PostFast and nowhere else
                )
            except requests.RequestException as error:
                if method == "GET" and again:
                    time.sleep(attempt)
                    continue
                reason = f"No answer from PostFast ({type(error).__name__})"
                raise PostFastError(reason, description=None if method == "GET" else MAYBE) from error
            if response.status_code == 429:
                wait = _retry_after(response)
                if again and wait is not None and wait <= self._max_wait:
                    time.sleep(wait)
                    continue
            elif response.status_code >= 500 and method == "GET" and again:
                time.sleep(attempt)
                continue
            return _answer(response, self._key)

    # ---- inside ----

    def _pages(self, filters: Dict[str, Any]) -> Iterator[Dict[str, Any]]:
        page = 0
        while True:
            answer = self.request("GET", "/social-posts", params={**filters, "page": page})
            yield from answer["data"]
            if not answer["pageInfo"]["hasNextPage"]:
                return
            page += 1

    def _upload(self, handle: BinaryIO, name: str, content_type: Optional[str]) -> Media:
        kind = content_type or _content_type(name)
        if isinstance(handle, io.TextIOBase):
            raise TypeError("Open the file in binary mode: open(path, 'rb')")
        seekable = getattr(handle, "seekable", None)  # some temporary files have none before Python 3.11
        if seekable is None or not seekable():
            with tempfile.TemporaryFile() as copy:  # a stream can be long, so not in memory
                shutil.copyfileobj(handle, copy)
                copy.seek(0)
                return self._send_file(copy, name, kind)
        return self._send_file(handle, name, kind)

    def _send_file(self, handle: BinaryIO, name: str, kind: str) -> Media:
        start = handle.tell()
        size = handle.seek(0, os.SEEK_END) - start
        handle.seek(start)
        if size <= 0:
            raise ValueError(f"Nothing to upload: {name or 'the file'} is empty")
        target = self.post("/file/get-signed-upload-urls", {"contentType": kind, "count": 1})[0]
        address = urlsplit(target["signedUrl"])
        if address.scheme != "https" and address.hostname not in ("localhost", "127.0.0.1"):
            raise PostFastError("The upload address isn't https, so nothing was sent")
        attempt = 0
        while True:
            again = attempt < RETRIES
            attempt += 1
            handle.seek(start)
            try:
                # Straight to storage, at an address made for this one file. The key stays home.
                response = self._session.put(
                    target["signedUrl"],
                    data=handle,
                    headers={"Content-Type": kind, "User-Agent": USER_AGENT},
                    timeout=(self._timeout, max(self._timeout, 300)),
                    allow_redirects=False,
                )
            except requests.RequestException as error:
                if again:
                    time.sleep(attempt)
                    continue
                # "from None": the original names the signed address, which should stay out of logs.
                raise PostFastError(f"The upload broke off ({type(error).__name__})") from None
            if response.status_code >= 500 and again:
                time.sleep(attempt)
                continue
            if not 200 <= response.status_code < 300:
                reason = re.search(r"<Message>(.*?)</Message>", response.text, re.S)
                raise PostFastError(
                    "The upload was refused",
                    status=response.status_code,
                    description=reason.group(1) if reason else None,
                    body=response.text,
                )
            return {"key": target["key"], "type": _media_type(kind)}


def _content_type(name: str) -> str:
    extension = os.path.splitext(name)[1].lower()
    kind = CONTENT_TYPES.get(extension) or mimetypes.guess_type(name)[0]
    if not kind:
        raise ValueError(
            f"Can't tell what kind of file {name or 'this'} is. Pass content_type, for example 'video/mp4'."
        )
    return kind


def _media_type(content_type: str) -> str:
    kind = content_type.split(";")[0].strip().lower()
    if kind.startswith("image/"):
        return "IMAGE"
    if kind.startswith("video/"):
        return "VIDEO"
    return "CAPTION" if kind in ("text/vtt", "application/x-subrip") else "DOCUMENT"


def _media_items(media: Iterable[Mapping[str, Any]]) -> List[Media]:
    if isinstance(media, (str, bytes, Mapping)):
        raise TypeError("media takes a list of what upload() returned: media=[pf.upload('clip.mp4')]")
    items: List[Media] = []
    for position, item in enumerate(media):
        if not isinstance(item, Mapping):
            raise TypeError("media takes what upload() returned: media=[pf.upload('clip.mp4')]")
        if item.get("type") == "DOCUMENT":
            raise ValueError("A document goes in controls={'linkedinAttachmentKey': item['key']}, not in media")
        if item.get("type") == "CAPTION":
            raise ValueError("Captions go in controls={'youtubeCaptionKey': item['key']}, not in media")
        items.append({"sortOrder": position, **item})
    return items


def _plain(value: Any) -> str:
    """A datetime as the API wants it: UTC, ISO 8601."""
    if not isinstance(value, datetime):
        raise TypeError(f"{type(value).__name__} can't be sent as JSON")
    if value.utcoffset() is None:
        raise ValueError(NO_ZONE)
    return value.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _query(params: Mapping[str, Any]) -> Dict[str, str]:
    return {name.rstrip("_"): _text(value) for name, value in params.items() if value is not None}


def _text(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, datetime):
        return _plain(value)
    if isinstance(value, (list, tuple, set, frozenset)):
        return ",".join(_text(one) for one in value)
    return str(value)


def _retry_after(response: requests.Response) -> Optional[int]:
    value = response.headers.get("Retry-After", "")
    return int(value) if value.isdigit() else None


def _answer(response: requests.Response, key: str) -> Any:
    status = response.status_code
    method = response.request.method
    body: Any = None
    whole = True
    if response.content:
        try:
            body = response.json()
        except ValueError:
            body, whole = response.text, False
    elif method != "HEAD" and response.headers.get("Content-Length", "0") != "0":
        whole = False  # it announced an answer and hung up; older versions of urllib3 let that pass
    changes = method not in ("GET", "HEAD")
    if 200 <= status < 300:
        if whole:
            return body
        raise PostFastError("The answer broke off", status=status, description=MAYBE if changes else None, body=body)
    message: Any = None
    description = None
    if isinstance(body, dict):
        message = body.get("message") or body.get("error")
        description = body.get("description")
    if isinstance(message, list):  # input validation answers with one line per problem
        message = "; ".join(str(line) for line in message)
    if status >= 500 and changes:
        description = description or MAYBE
    # An error text ends up in logs, so the key stays out of it even if a server were to repeat it.
    message = str(message or response.reason or "Unexpected answer").replace(key, "[your key]")
    description = str(description).replace(key, "[your key]") if description else None
    details = {"status": status, "description": description if description != message else None, "body": body}
    if status == 429:
        limited = RateLimitError(message, **details)
        limited.retry_after = _retry_after(response)
        raise limited
    raise PostFastError(message, **details)
