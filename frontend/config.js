/* Runtime API endpoint.
 *
 * Local dev (python -m frontend.serve): the dashboard is on :3000 and the API
 * on :8000, so an absolute cross-origin URL is required.
 *
 * Docker: the nginx image replaces this file with an empty string, making every
 * request same-origin through the /api proxy — no CORS, no baked-in hostname.
 */
window.API_BASE_URL = 'http://127.0.0.1:8000';
