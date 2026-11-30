'use strict';
// Fixed in-cluster, credential-free readiness endpoints. No redirects or body logs.
const http = require('node:http');
const endpoints = {
  ferretdb: 'http://ferretdb.spotify.svc.cluster.local:8088/debug/readyz',
  spotify: 'http://server.spotify.svc.cluster.local:8080/',
};
function probe(url, timeoutMs = 4000) {
  return new Promise((resolve) => {
    let finished = false;
    const finish = (ok) => {
      if (finished) return;
      finished = true;
      clearTimeout(timer);
      req.destroy();
      resolve(ok);
    };
    const req = http.get(url, { agent: false }, (res) => {
      // Readiness depends on status only; never wait for an unbounded response body.
      res.destroy();
      finish(res.statusCode === 200);
    });
    const timer = setTimeout(() => finish(false), timeoutMs);
    req.once('error', () => finish(false));
  });
}
module.exports = { probe };
if (require.main === module) {
  const url = endpoints[process.argv[2]];
  if (!url) process.exit(1);
  probe(url).then((ok) => process.exit(ok ? 0 : 1));
}
