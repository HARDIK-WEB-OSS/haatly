(function () {
  "use strict";
  var root = document.getElementById("account");
  var statusLine = document.getElementById("status");
  var form = document.getElementById("reset");
  var token = new URLSearchParams(window.location.search).get("token");

  function say(text) {
    statusLine.textContent = text;
  }

  function post(path, body) {
    return fetch(path, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body)
    });
  }

  if (!token) {
    say("This link is not complete. Open the link from your email again.");
    return;
  }
  if (root.getAttribute("data-action") === "verify") {
    post("/v1/auth/verify", { token: token }).then(function (response) {
      say(response.ok ? "Your email is confirmed." : "This link is not valid any more.");
    });
    return;
  }
  form.hidden = false;
  form.onsubmit = function (event) {
    event.preventDefault();
    var password = document.getElementById("password").value;
    post("/v1/auth/password-reset/confirm", { token: token, new_password: password })
      .then(function (response) {
        say(response.ok ? "Your password is changed. Sign in again." : "This link is not valid any more.");
      });
  };
}());
