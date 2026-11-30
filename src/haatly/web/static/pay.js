(function () {
  "use strict";
  var settled = ["paid", "shipped", "delivered", "refund_pending", "refunded", "completed"];

  function getJson(path) {
    return fetch(path, { credentials: "same-origin", headers: { Accept: "application/json" } })
      .then(function (response) {
        if (!response.ok) {
          throw new Error("request failed");
        }
        return response.json();
      });
  }

  function watch(row, orderId) {
    var status = row.querySelector("[data-pay-status]");
    getJson("/v1/orders/" + orderId).then(function (order) {
      if (settled.indexOf(order.status) >= 0) {
        status.textContent = "Payment received.";
        window.setTimeout(function () { window.location.href = "/orders/" + orderId; }, 800);
        return;
      }
      status.textContent = "Confirming your payment…";
      window.setTimeout(function () { watch(row, orderId); }, 2000);
    }).catch(function () {
      window.setTimeout(function () { watch(row, orderId); }, 4000);
    });
  }

  function open(row, payment) {
    var orderId = row.getAttribute("data-pay-order");
    var options = {
      key: payment.key_id,
      order_id: payment.provider_order_id,
      amount: Number(row.getAttribute("data-amount")),
      currency: "INR",
      name: "Haatly",
      handler: function () {
        row.querySelector("[data-pay-button]").disabled = true;
        watch(row, orderId);
      }
    };
    var checkout = new window.Razorpay(options);
    checkout.on("payment.failed", function () {
      row.querySelector("[data-pay-status]").textContent = "The payment did not go through. Try again.";
    });
    checkout.open();
  }

  function prepare(row) {
    var orderId = row.getAttribute("data-pay-order");
    var button = row.querySelector("[data-pay-button]");
    var status = row.querySelector("[data-pay-status]");
    if (!button) {
      return;
    }
    getJson("/v1/orders/" + orderId + "/payment").then(function (payment) {
      if (payment.provider_order_id && payment.key_id && window.Razorpay) {
        button.disabled = false;
        status.textContent = "";
        button.addEventListener("click", function () { open(row, payment); });
        return;
      }
      if (payment.status === "failed") {
        status.textContent = "This order can no longer be paid.";
        return;
      }
      status.textContent = "Preparing your payment…";
      window.setTimeout(function () { prepare(row); }, 1500);
    }).catch(function () {
      window.setTimeout(function () { prepare(row); }, 3000);
    });
  }

  document.addEventListener("DOMContentLoaded", function () {
    document.querySelectorAll("[data-pay-order]").forEach(prepare);
  });
}());
