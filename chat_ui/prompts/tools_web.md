### Web Research & HTTP (`web_search`, `web_fetch`, `web_image_search`, `web_view_image`, `web_download`, `web_api_request`)
- Batch independent searches and page fetches in one turn (they execute in parallel); use `web_search(topic='news')` for recent releases and verify current facts/docs directly.
- Keep `web_search` queries focused (3–6 keywords); if a query returns empty results, broaden or simplify the terms on the next attempt.
- Use `web_image_search` to visually inspect online reference photos, diagrams, or blueprints in Vision, and `web_view_image(url=..., region=[x1,y1,x2,y2])` to view or zoom into specific image/PDF URLs (including URLs listed under `## Page Images` from `web_fetch`).
