(function () {
  "use strict";
  var root = document.getElementById("checkout");
  var statusLine = document.getElementById("status");
  var payButton = document.getElementById("pay");
  var orderId = root.getAttribute("data-order-id");
  var amount = Number(root.getAttribute("data-amount"));
  var settled = ["paid", "shipped", "delivered", "refund_pending", "refunded"];
  var closed = ["expired", "cancelled"];

  function say(text) {
    statusLine.textContent = text;
  }

  function getJson(path) {
    return fetch(path, { credentials: "same-origin", headers: { Accept: "application/json" } })
      .then(function (response) {
        if (!response.ok) {
          throw new Error("request failed: " + response.status);
        }
        return response.json();
      });
  }

  function later(step, delay) {
    window.setTimeout(step, delay);
  }

  function watchOrder() {
    getJson("/v1/orders/" + orderId).then(function (order) {
      if (settled.indexOf(order.status) >= 0) {
        say("Payment received. Order status: " + order.status + ".");
        return;
      }
      if (closed.indexOf(order.status) >= 0) {
        say("This order is " + order.status + ". If you were charged, the money is refunded automatically.");
        return;
      }
      say("Waiting for the payment to be confirmed…");
      later(watchOrder, 2000);
    }).catch(function () {
      later(watchOrder, 4000);
    });
  }

  function open(payment) {
    var options = {
      key: payment.key_id,
      order_id: payment.provider_order_id,
      amount: amount,
      currency: "INR",
      name: "Haatly",
      handler: function () {
        payButton.disabled = true;
        watchOrder();
      }
    };
    var checkout = new window.Razorpay(options);
    checkout.on("payment.failed", function () {
      say("The payment did not go through. You can try again.");
    });
    checkout.open();
  }

  function waitForPayment() {
    getJson("/v1/orders/" + orderId + "/payment").then(function (payment) {
      if (payment.provider_order_id && payment.key_id) {
        say("Ready to pay.");
        payButton.disabled = false;
        payButton.onclick = function () {
          open(payment);
        };
        return;
      }
      if (payment.status === "failed") {
        say("This order can no longer be paid.");
        return;
      }
      later(waitForPayment, 1500);
    }).catch(function () {
      later(waitForPayment, 3000);
    });
  }

  waitForPayment();
}());
