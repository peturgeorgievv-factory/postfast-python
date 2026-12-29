# Changelog

## 0.1.0

First release.

- `accounts()`, `upload()`, `create_post()` and `posts()` for what most scripts do.
- `get()`, `post()`, `patch()` and `delete()` for every other endpoint in https://postfa.st/docs.
- Rate limits are waited out, up to a limit you set. A request that may have created something is never sent again by itself.
