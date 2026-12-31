"""live.net (L-006, stage L4 v0): phone camera -> server -> map back on the phone, with latency measured per leg.

See ``live/net/README.md`` and ``live/net/PROTOCOL.md``.
"""

SCHEMA = "live-net/0.1"
PROTOCOL = "patchwork-live-net"
PROTOCOL_VERSION = "0.3"  # L-010 (0.2): options, video / images as a source, result files, GET /api/server; L-011 (0.3): a mesh to take home
ACCEPTED_VERSIONS = ("0.1", "0.2", "0.3")  # what a client may speak: each only adds to the one before
