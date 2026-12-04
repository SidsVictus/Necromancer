/* Site settings. Blank api means static mode: the page reads only data/repos.js and data/pool.js.
   Set api to the API's address (for example "/api" or "https://example.org/api") to search and load
   the feed, the ledger and the domains from it; the data files stay as the first paint and the fallback.
   The API server serves its own copy of this file with api: "/api". */
window.NECRO_CONFIG = { api: "" };
