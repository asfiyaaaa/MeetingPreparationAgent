"""OneDrive file search and text extraction."""
import urllib.parse
from typing import Any, Dict, List

from mcp_server.graph_client import GraphClient, GraphError

MAX_EXTRACTED_CHARS = 4000


class DocumentsService:
    def __init__(self, graph: GraphClient) -> None:
        self.graph = graph

    async def search_onedrive_files(self, query: str) -> List[Dict[str, Any]]:
        try:
            data = await self.graph.get(f"/drive/root/search(q='{query}')")
        except GraphError:
            return []

        results = []
        for item in data.get("value", []):
            if "file" not in item:
                continue
            results.append(
                {
                    "id": item.get("id"),
                    "name": item.get("name"),
                    "webUrl": _to_viewer_url(item.get("webUrl", "")),
                }
            )
        return results[:3]

    async def get_file_content(self, file_id: str) -> Dict[str, Any]:
        url = f"{self.graph.base_path()}/drive/items/{file_id}/content"
        async with self.graph.session.get(url, headers=self.graph.headers()) as resp:
            if resp.status != 200:
                return {"file_id": file_id, "error": f"Could not read file content [{resp.status}]."}
            try:
                text_data = await resp.text()
            except UnicodeDecodeError:
                return {
                    "file_id": file_id,
                    "error": "Binary file format (Excel/Word/PDF); plain-text extraction is unsupported.",
                }
        # Truncate so a large document cannot blow the LLM context window.
        return {"file_id": file_id, "extracted_text": text_data[:MAX_EXTRACTED_CHARS]}


def _to_viewer_url(web_url: str) -> str:
    """Rewrite a raw SharePoint document path into an online OneDrive viewer link."""
    if "/_layouts/" in web_url or "/Documents/" not in web_url:
        return web_url

    base_site_url = web_url.split("/Documents/")[0]
    path = urllib.parse.urlparse(web_url).path
    parent_path = "/".join(path.split("/")[:-1])
    return (
        f"{base_site_url}/_layouts/15/onedrive.aspx"
        f"?id={urllib.parse.quote(path)}&parent={urllib.parse.quote(parent_path)}"
    )
