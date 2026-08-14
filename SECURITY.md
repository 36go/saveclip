# Deployment Security

SaveClip validates initial user URLs and validates DNS results, redirects, and the
connected peer for its thumbnail proxy. Thumbnail responses are also restricted
to signature-checked raster formats.

yt-dlp and its extractors use their own networking stack and can discover and
follow additional URLs after the initial request. Application-level validation
cannot reliably inspect every extractor connection or prevent DNS rebinding in
that separate stack. Production deployment must therefore block outbound access
to loopback, link-local, private, carrier-grade NAT, and cloud metadata address
ranges at the firewall, network-policy, or egress-proxy layer. If the deployment
platform cannot enforce those rules, treat downloader endpoints as retaining an
SSRF risk and do not expose them to untrusted users.

The thumbnail proxy deadline bounds application-controlled connect and read
operations. Operating-system DNS resolution can still exceed that deadline on a
misconfigured resolver, so deployments should also enforce resolver timeouts.
