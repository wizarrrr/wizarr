// Safari plays a video only when the server can send a part of the file.
// Cloudflare's static files always send all of it, so this Worker cuts out the
// part that the browser asks for. wrangler.jsonc sends only the video here.

export default {
  async fetch(request, env) {
    const file = await env.ASSETS.fetch(request);
    if (file.status !== 200) return file;

    const headers = new Headers(file.headers);
    headers.set("Accept-Ranges", "bytes");

    const range = request.method === "GET" && request.headers.get("Range");
    const ifRange = request.headers.get("If-Range");
    if (!range || (ifRange && ifRange !== headers.get("ETag"))) {
      return new Response(file.body, { status: 200, headers });
    }

    const data = await file.arrayBuffer();
    const part = parseRange(range, data.byteLength);
    if (part === null) return new Response(data, { status: 200, headers });

    if (part === "unsatisfiable") {
      headers.set("Content-Range", `bytes */${data.byteLength}`);
      headers.delete("Content-Length");
      headers.delete("Cache-Control");
      return new Response(null, { status: 416, headers });
    }

    const { start, end } = part;
    headers.set("Content-Range", `bytes ${start}-${end}/${data.byteLength}`);
    headers.set("Content-Length", String(end - start + 1));
    return new Response(data.slice(start, end + 1), { status: 206, headers });
  },
};

// One range: "bytes=0-1", "bytes=500-" or "bytes=-500". For anything else
// (several ranges, another unit) the answer is null: send the full file.
function parseRange(value, size) {
  const match = /^bytes=(\d*)-(\d*)$/.exec(value.trim());
  if (!match || (match[1] === "" && match[2] === "")) return null;

  if (match[1] === "") {
    const length = Math.min(Number(match[2]), size);
    if (length === 0) return "unsatisfiable";
    return { start: size - length, end: size - 1 };
  }

  const start = Number(match[1]);
  const end = match[2] === "" ? size - 1 : Math.min(Number(match[2]), size - 1);
  if (match[2] !== "" && Number(match[2]) < start) return null;
  if (start >= size) return "unsatisfiable";
  return { start, end };
}
