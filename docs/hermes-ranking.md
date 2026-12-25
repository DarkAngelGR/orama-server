# AI ranking through Hermes (approved 2026-12-25)

Keep the `recommendations/` service (history, feedback, filtering, diversity, metrics, HTTP API).
Replace its only local model (Ollama embeddings) with a ranking call to Hermes.

- Hermes is a tool-free OpenAI-compatible endpoint on the same host: `POST {HERMES_URL}/chat/completions`,
  `Authorization: Bearer {HERMES_API_KEY}`. Model is chosen by Hermes (Codex), a call takes about 5-20 s.
- `rank()` never calls Hermes synchronously (the caller waits 5 s). It returns the existing metadata
  ranking at once, and a background thread asks Hermes. The next request for the same input gets Hermes's order.
- Hermes gets: up to 30 favourite titles, search text, mood, and up to 40 top metadata-scored candidates
  (short id, title, year, genres, short overview). It returns JSON `{"picks":[{"id","reason"}]}`.
  Unknown or repeated ids are ignored; reasons are capped at 120 characters. Picks lead in Hermes order,
  but hidden, "less like this", the short mood and franchise diversity still apply. Everything else keeps
  the metadata order after the picks. Hidden, watched and less-liked handling stays.
- Cache answers in the service's sqlite, keyed by a hash of favourites, candidate ids, query and mood,
  for 24 h. One call at a time, and a hard cap on calls per hour (env `HERMES_MAX_PER_HOUR`, default 20)
  so a busy TV cannot drain the Codex quota. A failed or unparsable call falls back to metadata order
  and is not retried for 10 minutes.
- No `HERMES_URL`/`HERMES_API_KEY`: metadata ranking only, as when Ollama was down.
- Remove Ollama, `EMBED_MODEL`, `OLLAMA_URL` and the embedding table code. `compose.yaml` becomes one
  service with `network_mode: host` (Hermes listens on 127.0.0.1) and a `BIND_IP` for the service itself.
