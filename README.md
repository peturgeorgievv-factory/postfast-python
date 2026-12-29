# PostFast Python client

The official Python client for [PostFast](https://postfa.st), the social media scheduler. Upload media and schedule posts to Instagram, TikTok, YouTube, Facebook, LinkedIn, X, Threads, Pinterest, Bluesky, Telegram and Google Business Profile from your own scripts.

```bash
pip install postfast
```

## Schedule a video on several networks

```python
from datetime import datetime, timedelta, timezone

from postfast import PostFast

pf = PostFast()  # reads the POSTFAST_API_KEY environment variable

networks = ("INSTAGRAM", "TIKTOK", "YOUTUBE")
accounts = [
    account["id"]
    for account in pf.accounts()
    if account["platform"] in networks and account["connectionStatus"] == "CONNECTED"
]

video = pf.upload("clip.mp4")

pf.create_post(
    accounts,
    "Behind the scenes of our new release",
    media=[video],
    scheduled_at=datetime.now(timezone.utc) + timedelta(hours=1),
    controls={"instagramPublishType": "REEL"},
)
```

`create_post` takes one account or up to 15 and returns the new ids: `{"postIds": [...]}`, one for each account.

To get a key, open **API** in PostFast's sidebar and click **Generate API Key**. That page is open to workspace admins. New to PostFast? Start the 7-day free trial at [app.postfa.st](https://app.postfa.st), no card needed. A key belongs to one workspace. Keep it on your server or in your own scripts, never in a web page.

## What it does for you

- **Uploads:** one call for a path or an open file. The same upload can go to several accounts.
- **Times:** give a `datetime` with a time zone and it is sent in UTC. A `datetime` without one is refused, so nothing goes out hours early.
- **Rate limits:** when PostFast asks for a pause of up to a minute, the client waits and tries again, twice at most. Set `PostFast(max_wait=...)` for longer or shorter pauses.
- **No double posts:** if the connection breaks while a post is being created, nothing is sent again by itself. You get an error that says to check first.
- **Errors:** every refusal is a `PostFastError` with the `status`, the API's `message` and, when there is one, a `description` in plain words.

## Drafts, approval and settings for one network

In the examples below, names such as `account_id`, `post_id` and `when` stand for your own values.

```python
pf.create_post(account_id, "Still thinking about this one", draft=True)

pf.create_post(account_id, "For the client to check", scheduled_at=when, needs_approval=True)

document = pf.upload("report.pdf")
pf.create_post(
    linkedin_id,
    "Our yearly report",
    scheduled_at=when,
    controls={"linkedinAttachmentKey": document["key"], "linkedinAttachmentTitle": "Yearly report"},
)
```

`controls` takes the settings listed for each network in the [API documentation](https://postfa.st/docs), under the same names. They count for every account in the call, so use separate calls for networks that need different ones.

## Read what is scheduled, published or failed

```python
for post in pf.posts(statuses="FAILED"):
    print(post["platform"], post["scheduledAt"], post["lastError"])

week = pf.posts(platforms=["INSTAGRAM", "TIKTOK"], from_=start, to=end)
```

`posts()` goes through every page. The filters carry the API's own names: `statuses`, `platforms`, `socialMediaIds`, `ids`, `from_`, `to`. `from` is a word Python keeps for itself, so it is written `from_`.

## Every other endpoint

`get`, `post`, `patch` and `delete` take any path from the [documentation](https://postfa.st/docs), so everything PostFast adds works at once:

```python
pf.patch(f"/social-posts/{post_id}", {"scheduledAt": new_time})
pf.delete(f"/social-posts/{post_id}")
pf.get("/social-posts/analytics", startDate=start, endDate=end)
pf.get("/social-inbox/conversations", unreadOnly=True)
pf.post(f"/social-inbox/items/{item_id}/reply", {"text": "Thank you!"})
```

## Errors

```python
from postfast import PostFastError, RateLimitError

try:
    pf.create_post(account_id, text, scheduled_at=when)
except RateLimitError as error:
    print("Try again in", error.retry_after, "seconds")
except PostFastError as error:
    if error.message == "subscription.required":
        print(error.description)
    else:
        raise
```

## More

- [API documentation](https://postfa.st/docs): every endpoint and field, with examples in Python
- PostFast for AI assistants: [the MCP server](https://postfa.st/mcp)
- PostFast's packages on npm: `postfast`, `postfast-mcp`, `n8n-nodes-postfast` and `strapi-plugin-postfast`
- Help: support@postfa.st

Python 3.9 or newer. MIT license.
