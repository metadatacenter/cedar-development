import http from "node:http";

const LANDING_PAGE = /url:"([^"]*)"/g;

function errorsBody(status, source, title) {
  const error = { status: String(status), title };
  if (source != null) error.source = source;
  return JSON.stringify({ errors: [error] });
}

function unpublishable(attributes) {
  if (attributes?.event !== "publish") return null;
  const required = [
    ["url", attributes?.url],
    ["creators/0/name", attributes?.creators?.[0]?.name],
    ["titles/0/title", attributes?.titles?.[0]?.title],
    ["publisher", attributes?.publisher],
    ["publicationYear", attributes?.publicationYear],
    ["types/resourceTypeGeneral", attributes?.types?.resourceTypeGeneral],
  ];
  for (const [source, value] of required) {
    if (value == null || String(value).trim() === "") {
      return { status: 422, body: errorsBody(422, source, "can't be blank") };
    }
  }
  return null;
}

function storedAttributes(doi, state, attributes) {
  const copy = structuredClone(attributes ?? {});
  delete copy.event;
  const slash = doi.indexOf("/");
  copy.doi = doi;
  copy.prefix = slash >= 0 ? doi.slice(0, slash) : "";
  copy.suffix = slash >= 0 ? doi.slice(slash + 1) : "";
  copy.state = state;
  return copy;
}

function entryFor(attributes) {
  return {
    id: attributes.doi,
    type: "dois",
    attributes: structuredClone(attributes),
  };
}

function documentFor(attributes) {
  return JSON.stringify({ data: entryFor(attributes) });
}

function readBody(req) {
  return new Promise((resolve, reject) => {
    const chunks = [];
    req.on("data", chunk => chunks.push(chunk));
    req.on("end", () => resolve(Buffer.concat(chunks).toString("utf8")));
    req.on("error", reject);
  });
}

function decodeDoiPath(pathname) {
  if (!pathname.startsWith("/dois/")) return null;
  const raw = pathname.slice("/dois/".length);
  if (!raw) return null;
  return decodeURIComponent(raw);
}

function classifyCall(method, pathname) {
  if (pathname !== "/dois" && !pathname.startsWith("/dois/")) return null;
  const oneDoi = decodeDoiPath(pathname) !== null;
  switch (method) {
    case "POST": return oneDoi ? null : "CREATE";
    case "PUT": return oneDoi ? "UPDATE" : null;
    case "GET": return oneDoi ? "READ" : "LIST";
    default: return null;
  }
}

/**
 * Local HTTP stand-in for DataCite's REST API, bound strictly to 127.0.0.1 on an ephemeral port.
 *
 * Speaks the DataCite endpoints cedar-bridge-server calls (`GET /dois`, `POST /dois`,
 * `PUT /dois/{doi}`, `GET /dois/{doi}`), checks Basic Auth on every DataCite request, tracks
 * draft vs. findable state and events, and records every request so tests can prove zero
 * DataCite traffic on refused `/datacite/doi-metadata/{id}` calls.
 *
 * Also exposes `/noop-comptox/` returning empty lists so an isolated temporary bridge server
 * does not contact the live EPA CompTox API during DOI tests.
 */
export async function startDataCiteStandIn({
  repositoryId = "CEDAR.E2E",
  password,
  prefix = "10.82658",
} = {}) {
  if (!password) throw new Error("startDataCiteStandIn requires a test password");
  const expectedAuth = "Basic " + Buffer.from(`${repositoryId}:${password}`, "utf8").toString("base64");
  const held = new Map();
  const requests = [];

  function reply(res, status, body, contentType = "application/vnd.api+json") {
    const bytes = Buffer.from(body, "utf8");
    res.writeHead(status, {
      "Content-Type": contentType,
      "Content-Length": bytes.length,
    });
    res.end(bytes);
  }

  function handleList(searchParams) {
    const rawQuery = searchParams.get("query") ?? "";
    const landingPages = [...rawQuery.matchAll(LANDING_PAGE)].map(m => m[1]);
    const draftsOnly = searchParams.get("state") === "draft";
    const data = [];
    for (const attributes of held.values()) {
      const urlMatches = landingPages.length === 0 || landingPages.includes(attributes.url ?? "");
      const stateMatches = !draftsOnly || attributes.state === "draft";
      if (urlMatches && stateMatches) data.push(entryFor(attributes));
    }
    return { status: 200, body: JSON.stringify({ data, meta: { total: data.length } }) };
  }

  function handleCreate(rawBody) {
    let parsed;
    try {
      parsed = JSON.parse(rawBody);
    } catch {
      return { status: 400, body: errorsBody(400, null, "Malformed JSON body") };
    }
    const attributes = parsed?.data?.attributes;
    if (!attributes || typeof attributes !== "object") {
      return { status: 422, body: errorsBody(422, "data.attributes", "missing attributes") };
    }
    const refusal = unpublishable(attributes);
    if (refusal) return refusal;
    const doi = typeof attributes.doi === "string" ? attributes.doi : "";
    if (!doi.startsWith(`${prefix}/`)) {
      return { status: 422, body: errorsBody(422, "doi", "The DOI is not under this repository's prefix") };
    }
    if (held.has(doi)) {
      return { status: 422, body: errorsBody(422, "doi", "This DOI has already been taken") };
    }
    const event = typeof attributes.event === "string" ? attributes.event : null;
    const state = event === "publish" ? "findable" : "draft";
    const stored = storedAttributes(doi, state, attributes);
    held.set(doi, stored);
    return { status: 201, body: documentFor(stored), doi, event, state };
  }

  function handleUpdate(doi, rawBody) {
    const current = held.get(doi);
    if (!current) {
      return { status: 404, body: errorsBody(404, null, "The resource you are looking for doesn't exist.") };
    }
    let parsed;
    try {
      parsed = JSON.parse(rawBody);
    } catch {
      return { status: 400, body: errorsBody(400, null, "Malformed JSON body") };
    }
    const attributes = parsed?.data?.attributes;
    if (!attributes || typeof attributes !== "object") {
      return { status: 422, body: errorsBody(422, "data.attributes", "missing attributes") };
    }
    const refusal = unpublishable(attributes);
    if (refusal) return refusal;
    const event = typeof attributes.event === "string" ? attributes.event : null;
    const state = event === "publish" ? "findable" : current.state;
    const stored = storedAttributes(doi, state, attributes);
    held.set(doi, stored);
    return { status: 200, body: documentFor(stored), doi, event, state };
  }

  const server = http.createServer(async (req, res) => {
    try {
      const url = new URL(req.url ?? "/", "http://127.0.0.1");
      if (url.pathname.startsWith("/noop-comptox/")) {
        await readBody(req);
        reply(res, 200, "[]", "application/json");
        return;
      }

      const rawBody = await readBody(req);
      const method = req.method ?? "GET";
      const call = classifyCall(method, url.pathname);
      const pathDoi = decodeDoiPath(url.pathname);
      const authorized = req.headers.authorization === expectedAuth;

      if (!call) {
        const status = url.pathname === "/dois" || url.pathname.startsWith("/dois/") ? 405 : 404;
        requests.push({ method, path: url.pathname, query: url.search, call: null, authorized, status, doi: pathDoi, event: null });
        reply(res, status, errorsBody(status, null, status === 405 ? "Method Not Allowed" : "Not Found"));
        return;
      }

      if (!authorized) {
        requests.push({ method, path: url.pathname, query: url.search, call, authorized: false, status: 401, doi: pathDoi, event: null });
        reply(res, 401, errorsBody(401, null, "Bad credentials."));
        return;
      }

      let outcome;
      if (call === "LIST") {
        outcome = handleList(url.searchParams);
      } else if (call === "READ") {
        const found = held.get(pathDoi);
        outcome = found
          ? { status: 200, body: documentFor(found), doi: pathDoi, state: found.state }
          : { status: 404, body: errorsBody(404, null, "The resource you are looking for doesn't exist."), doi: pathDoi };
      } else if (call === "CREATE") {
        outcome = handleCreate(rawBody);
      } else {
        outcome = handleUpdate(pathDoi, rawBody);
      }

      requests.push({
        method,
        path: url.pathname,
        query: url.search,
        call,
        authorized: true,
        status: outcome.status,
        doi: outcome.doi ?? pathDoi,
        event: outcome.event ?? null,
        state: outcome.state ?? null,
      });
      reply(res, outcome.status, outcome.body);
    } catch (error) {
      reply(res, 500, errorsBody(500, null, String(error?.message ?? error)));
    }
  });

  await new Promise((resolve, reject) => {
    server.once("error", reject);
    server.listen(0, "127.0.0.1", resolve);
  });

  const address = server.address();
  if (!address || typeof address === "string") {
    await new Promise(resolve => server.close(resolve));
    throw new Error("Stand-in DataCite server did not bind an IPv4 loopback port");
  }
  const baseUrl = `http://127.0.0.1:${address.port}`;
  const endpoint = `${baseUrl}/dois`;
  const compToxPrefix = `${baseUrl}/noop-comptox/`;

  return {
    port: address.port,
    baseUrl,
    endpoint,
    compToxPrefix,
    prefix,
    repositoryId,
    requests: () => requests.map(entry => ({ ...entry })),
    dataCiteRequestCount: () => requests.length,
    dois: () => [...held.keys()],
    record: doi => (held.has(doi) ? structuredClone(held.get(doi)) : null),
    state: doi => held.get(doi)?.state ?? null,
    close: () => new Promise(resolve => server.close(() => resolve())),
  };
}
