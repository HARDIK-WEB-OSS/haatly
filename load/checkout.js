import http from "k6/http";
import { check, fail } from "k6";

const BASE = __ENV.HAATLY_BASE || "https://localhost:8443";
const VARIANT = __ENV.HAATLY_VARIANT || fail("set HAATLY_VARIANT to a stocked variant id");
const STORE = __ENV.HAATLY_STORE || fail("set HAATLY_STORE to its store id");
const BUYERS = JSON.parse(open(__ENV.HAATLY_BUYERS || "./buyers.json"));

export const options = {
  insecureSkipTLSVerify: true,
  scenarios: {
    checkout: { executor: "per-vu-iterations", vus: Math.min(BUYERS.length, 25), iterations: 2, maxDuration: "5m" }
  },
  thresholds: {
    "http_req_failed{kind:checkout}": ["rate<0.02"],
    "http_req_duration{kind:checkout}": ["p(95)<1500"]
  },
  summaryTrendStats: ["p(50)", "p(95)", "p(99)", "max"]
};

export default function () {
  const buyer = BUYERS[(__VU - 1) % BUYERS.length];
  const headers = {
    "Content-Type": "application/json",
    "Origin": BASE,
    "Cookie": `haatly_session=${buyer.token}`,
    "Idempotency-Key": `load-${__VU}-${__ITER}-${Date.now()}`
  };
  const body = JSON.stringify({
    store_id: STORE,
    lines: [{ variant_id: VARIANT, quantity: 1 }],
    delivery_address: "Load test, 12 MG Road, Bengaluru 560001",
    delivery_pin: "560001"
  });
  const placed = http.post(`${BASE}/v1/checkout`, body, { headers, tags: { kind: "checkout" } });
  check(placed, { "placed or sold out": (r) => r.status === 201 || r.status === 409 });
  if (placed.status === 201) {
    const order = placed.json("order.id");
    const cancel = http.post(`${BASE}/v1/orders/${order}/cancel`, null, {
      headers: { ...headers, "Idempotency-Key": `cancel-${order}` },
      tags: { kind: "cancel" }
    });
    check(cancel, { "cancelled": (r) => r.status === 200 });
  }
}
