"""Public search result discovery and bounded reading of those results."""

from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen
from xml.etree import ElementTree

from .tools import ToolOverlay


def search_results(query):
    url = "https://cn.bing.com/search?" + urlencode({"q": query, "format": "rss", "setlang": "en-US"})
    with urlopen(
        Request(url, headers={"User-Agent": "TrustRSI/1.0 (public research)"}), timeout=12
    ) as response:
        body = response.read(256 * 1024 + 1)
    if len(body) > 256 * 1024:
        raise ValueError("Search feed size exceeded")
    return [
        {
            "title": item.findtext("title", "")[:240],
            "url": item.findtext("link"),
            "snippet": item.findtext("description", "")[:700],
        }
        for item in ElementTree.fromstring(body).findall("./channel/item")[:6]
        if urlsplit(item.findtext("link", "")).scheme in ("https", "http")
    ]


class PublicSearchTools(ToolOverlay):
    system_prompt = (
        "Use public_search to find sources. Use read_result on the exact URL of a result "
        "to see the public page. Aim for at most six focused lookups, then give your answer "
        "in the format the question requests."
    )
    schemas = {
        "public_search": {
            "name": "public_search",
            "description": "Search the public web.",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string"}},
                "required": ["query"],
            },
        },
        "read_result": {
            "name": "read_result",
            "description": "Read a URL returned by public_search.",
            "parameters": {"type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"]},
        },
    }
    claude_mcp = True
    claude_prompt = system_prompt
    claude_schemas = schemas

    def __init__(self, task):
        self.identity = {"task_id": task.task_id, "search_service": "Bing RSS", "reader": "FlashRSI direct"}
        self.urls = set()
        self.records = []

    def call(self, body):
        from flashrsi.integrations._browsecomp_web import read

        name, args = body["name"], body["arguments"]
        if len(self.records) >= 16:
            return {"error": "Public lookup limit reached"}
        try:
            if name == "public_search":
                query = args.get("query")
                if not isinstance(query, str) or not 0 < len(query.strip()) <= 500:
                    raise ValueError("Supply a search query of 1–500 characters")
                hits = search_results(query)
                self.urls.update(item["url"] for item in hits)
                result = {"matches": hits}
            elif name == "read_result" and args.get("url") in self.urls:
                result = read({"timeout": 10, "max_page_chars": 4500}, args["url"])
            else:
                raise ValueError("Read requires a URL returned by this task search")
        except (ValueError, OSError, ElementTree.ParseError) as error:
            result = {"error": type(error).__name__}
        self.records.append({"tool": name, "arguments": args, "result": result})
        return result
