# `ui/` — Vite + React + TypeScript frontend

Mirrors `references/arango-cypher-py/ui/`. Bootstrap with:

```bash
cd ui
npm install
npm run dev
```

The dev server proxies API calls to `http://localhost:8001`
(`vite.config.ts`). The service listens on 8000 unless `PORT` says otherwise,
so start one to match the other: `PORT=8001 python main.py`, or
`SPARQL_API_TARGET=http://localhost:8000 npm run dev`. Before a pull request, run what CI runs: `npm run lint`,
`npm test` and `npm run build`.

Component map (1:1 with the Cypher UI where it carries over) lives in
`.cursor/rules/400-frontend-ui.mdc`. The key UX delta vs Cypher: render
RDF literal nodes as collapsed properties on their subject node by
default, with a toggle to opt back into raw triple view. The result
Graph tab also offers a Conceptual renderer, which styles that same
graph from the ontology; the `@cgv/core` and `@cgv/react` packages are
the vendored tarballs in `vendor/`.
