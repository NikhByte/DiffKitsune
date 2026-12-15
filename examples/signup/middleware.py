"""Three middlewares. The defaults layer rebuilds the request and resets locale."""

from dataclasses import replace


def lowercase_email(request):
    return replace(request, email=request.email.lower())


def apply_defaults(request):
    # Bug: copies fields one by one and forgets the caller's locale.
    return type(request)(request.email, request.password, "en-US",
                         request.referrer or "direct", request.received, request.tags)


def tag_source(request):
    return replace(request, tags=request.tags | {"signup"})


LAYERS = [lowercase_email, apply_defaults, tag_source]
