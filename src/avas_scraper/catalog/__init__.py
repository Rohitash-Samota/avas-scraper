"""Construction-material product collection.

The price collector in the package above answers "what does cement cost in Jaipur this week". This
package answers a different question — "what construction products exist, and what does each listing
say about them" — and keeps a catalogue of products rather than a queue of rate observations.

The two share the polite :class:`~avas_scraper.fetcher.Fetcher` deliberately. robots.txt, per-host
pacing and bounded retries are the terms on which reading someone else's site is acceptable at all,
and a second collector that reimplemented them would eventually drift from the first.
"""
