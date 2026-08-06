/* Container build of frontend/config.js.
 *
 * Empty base URL = same origin: the browser calls /api/... and nginx proxies
 * it to the backend. No CORS, and no hostname baked into the image.
 *
 * The repo's frontend/config.js points at 127.0.0.1:8000 instead, for local
 * `python frontend/serve.py` runs where the two are on different ports.
 */
window.API_BASE_URL = '';
