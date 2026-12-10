"""A stalled loopback server must not drop a source from the shared cloud seed."""

import time

import pytest
from werkzeug import Response

from tests.test_cloud_embed import seed
from tests.test_cloud_run import BODY
from tests.test_cloud_run import world as world  # noqa: PLC0414 -- Shared offline fixture.

# Longer than httpx's 5 s default, which LocalFetcher used to inherit.
STALL_SECONDS = 6


@pytest.mark.parametrize("many", [False, True])
def test_seed_keeps_all_sources_when_one_response_stalls(world, httpserver, many):
    stalled = []

    def slow(request):
        time.sleep(STALL_SECONDS)
        stalled.append(request.path)
        return Response(BODY, content_type="text/plain")

    httpserver.expect_oneshot_request("/source1.txt").respond_with_handler(slow)
    seed(world, many=many)  # Asserts 6 (or 120) pending chunks.
    assert stalled == ["/source1.txt"]
