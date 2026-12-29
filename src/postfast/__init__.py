"""The official Python client for PostFast (https://postfa.st), the social media scheduler.

    from postfast import PostFast

    pf = PostFast()              # reads the POSTFAST_API_KEY environment variable
    video = pf.upload("clip.mp4")
    pf.create_post(account_id, "New video", media=[video], scheduled_at=when)

Every endpoint and field: https://postfa.st/docs
"""

from ._client import PostFast, PostFastError, RateLimitError
from ._version import __version__

__all__ = ["PostFast", "PostFastError", "RateLimitError", "__version__"]
