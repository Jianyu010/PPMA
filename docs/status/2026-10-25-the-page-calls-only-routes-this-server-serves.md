- 2026-10-25 — **The page calls only routes this server serves (#773)**: the GUI's one door is
  `client.js`, and it degrades on purpose — `call` reads 404 and 405 as `Missing`, the area drops to
  its in-memory preview, and the owner keeps seeing stand-in data with a "not checked yet" label.
  That is correct for a backend that has not landed yet and silent for a rename: nothing in the
  repository compared the routes the page asks for against the routes this app serves. Something
  does now. The call sites are read out of the client by balanced-paren argument splitting, so a
  path built by `encodeURIComponent` or by a template constant is read rather than skipped; the
  `${...}` placeholders become wildcards the server's own `{param}` accepts; and the route table is
  walked through FastAPI's nested routers, because 0.143 mounts included routers instead of copying
  their routes onto the app. 73 distinct (method, path) calls are compared with the 92 routes of a
  composed app built the way the routing-card test builds it — `agent="configured"`, since the
  local router is mounted only when the engine manager exists. Three mutations prove the seam: a
  renamed server route reports `GET /_local/routing (served for PUT instead)`, a `PUT` turned into a
  `POST` reports the methods that do serve it, and a client path with no route reports itself. Two
  floors make a parse that stops seeing calls, or a walk that stops finding routers, fail instead of
  comparing two empty sets, and no browser is involved: this is a comparison of names.