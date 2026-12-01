import http from "k6/http";
import { check } from "k6";

const BASE = __ENV.HAATLY_BASE || "https://localhost:8443";
const PIN = __ENV.HAATLY_PIN || "560001";
const TERMS = ["saree", "silk", "kurta", "cotton", "dupatta", "handloom"];

export const options = {
  insecureSkipTLSVerify: true,
  scenarios: {
    browse: { executor: "constant-vus", vus: 20, duration: "60s" }
  },
  thresholds: {
    "http_req_failed": ["rate<0.01"],
    "http_req_duration{kind:api}": ["p(95)<300"],
    "http_req_duration{kind:page}": ["p(95)<800"]
  },
  summaryTrendStats: ["p(50)", "p(95)", "p(99)", "max"]
};

export default function () {
  const term = TERMS[Math.floor(Math.random() * TERMS.length)];
  const api = http.get(`${BASE}/v1/browse?q=${term}&sort=relevance`, { tags: { kind: "api" } });
  check(api, { "browse 200": (r) => r.status === 200 });
  const near = http.get(`${BASE}/v1/discover/stores?pin_code=${PIN}&radius_km=25`, { tags: { kind: "api" } });
  check(near, { "discover 200": (r) => r.status === 200 });
  const page = http.get(`${BASE}/c/sarees?sort=price`, { tags: { kind: "page" } });
  check(page, { "listing 200": (r) => r.status === 200 });
}
