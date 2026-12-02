(function () {
  "use strict";
  var RECENT_KEY = "haatly.recent";
  var RECENT_MAX = 8;

  function readRecent() {
    try {
      var stored = JSON.parse(window.localStorage.getItem(RECENT_KEY) || "[]");
      return Array.isArray(stored) ? stored.filter(function (id) { return /^[0-9a-f-]{36}$/.test(id); }) : [];
    } catch (error) {
      return [];
    }
  }

  function writeRecent(ids) {
    try {
      window.localStorage.setItem(RECENT_KEY, JSON.stringify(ids.slice(0, RECENT_MAX)));
    } catch (error) {
      return;
    }
  }

  function rememberProduct() {
    var page = document.querySelector("[data-product-id]");
    if (!page) {
      return;
    }
    var id = page.getAttribute("data-product-id");
    writeRecent([id].concat(readRecent().filter(function (other) { return other !== id; })));
  }

  function showRecent() {
    var section = document.getElementById("recently-viewed");
    var target = document.getElementById("recent-items");
    var ids = readRecent();
    if (!section || !target || ids.length === 0) {
      return;
    }
    var query = ids.map(function (id) { return "id=" + encodeURIComponent(id); }).join("&");
    fetch("/fragments/recent?" + query, { credentials: "same-origin" })
      .then(function (response) { return response.ok ? response.text() : ""; })
      .then(function (html) {
        if (html.trim()) {
          target.innerHTML = html;
          section.hidden = false;
        }
      });
  }

  function confirmations() {
    document.addEventListener("click", function (event) {
      var button = event.target.closest("[data-confirm]");
      if (button && !window.confirm(button.getAttribute("data-confirm"))) {
        event.preventDefault();
      }
    });
  }

  function autosubmit() {
    document.addEventListener("change", function (event) {
      if (event.target.matches("[data-autosubmit]")) {
        event.target.form.submit();
      }
    });
  }

  function zoom() {
    var dialog = document.getElementById("zoom");
    var image = document.getElementById("zoom-img");
    if (!dialog || !image || typeof dialog.showModal !== "function") {
      return;
    }
    document.addEventListener("click", function (event) {
      var link = event.target.closest("[data-zoom]");
      if (!link) {
        return;
      }
      event.preventDefault();
      image.src = link.getAttribute("href");
      dialog.showModal();
    });
  }

  function say(box, text) {
    var line = box.querySelector("[data-upload-status]");
    if (line) {
      line.textContent = text;
    }
  }

  function uploadOne(productId, file) {
    return fetch("/v1/seller/products/" + productId + "/images", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": file.type || "application/octet-stream" },
      body: file
    });
  }

  function uploader() {
    var box = document.querySelector("[data-uploader]");
    if (!box) {
      return;
    }
    var input = box.querySelector("input[type=file]");
    var productId = box.getAttribute("data-product-id");
    input.addEventListener("change", function () {
      var files = Array.prototype.slice.call(input.files);
      var done = 0;
      var failed = 0;
      say(box, "Uploading " + files.length + " photo(s)…");
      files.reduce(function (chain, file) {
        return chain.then(function () {
          return uploadOne(productId, file).then(function (response) {
            if (response.ok) {
              done += 1;
            } else {
              failed += 1;
            }
          });
        });
      }, Promise.resolve()).then(function () {
        say(box, done + " uploaded" + (failed ? ", " + failed + " not accepted" : "") + ".");
        if (done) {
          window.location.reload();
        }
      });
    });
  }

  function selectOnFocus() {
    document.querySelectorAll("[data-select-on-focus]").forEach(function (field) {
      field.addEventListener("focus", function () { field.select(); });
    });
  }

  function filtersOpenOnWideScreens() {
    var panel = document.querySelector("[data-filters]");
    if (panel && window.matchMedia("(min-width: 1024px)").matches) {
      panel.open = true;
    }
  }

  function registerWorker() {
    if ("serviceWorker" in navigator) {
      navigator.serviceWorker.register("/sw.js").catch(function () { return null; });
    }
  }

  document.addEventListener("DOMContentLoaded", function () {
    filtersOpenOnWideScreens();
    rememberProduct();
    showRecent();
    confirmations();
    autosubmit();
    zoom();
    uploader();
    selectOnFocus();
    registerWorker();
  });
}());
