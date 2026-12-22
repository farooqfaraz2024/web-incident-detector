/*
 * JavaScript error beacon
 * -----------------------
 * Reports browser errors to the web server as a tiny GET request:
 *   /collect/js-error?m=<message>&s=<source>&l=<line>&c=<column>&p=<page>&v=<GTM version>&t=error|rejection
 * The request lands in the normal Nginx/Apache access log, so no extra service is needed.
 *
 * WHERE TO PUT IT: inline in the <head> of every page, BEFORE the Google Tag Manager snippet.
 * Do not load it through GTM: if a GTM tag breaks the page, a beacon inside GTM may break too.
 *
 * Works alongside AppDynamics or any other monitoring: it adds the GTM container version to
 * every error, which is what links an incident to the GTM publish that caused it.
 *
 * Privacy: sends no cookies or user IDs; the page is sent without its query string; e-mail
 * addresses and long numbers are masked in messages and URLs.
 */
(function () {
  "use strict";
  var ENDPOINT = "/collect/js-error";
  var MAX_PER_PAGE = 5;       // never flood the server from one page view
  var SAMPLE_RATE = 1.0;      // set to 0.1 to report from 10% of page views on very busy sites
  if (Math.random() >= SAMPLE_RATE) return;

  var sent = 0;
  var seen = {};

  function clean(text, max) {
    return String(text || "")
      .replace(/[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}/gi, "[email]")
      .replace(/\+?\d[\d\s-]{7,}\d/g, "[number]")
      .slice(0, max);
  }

  function sourceUrl(src) {
    if (!src) return "";
    try {
      var u = new URL(src, location.href);
      var id = u.searchParams.get("id");      // keep only the container id for gtm.js
      return clean(u.origin + u.pathname + (id ? "?id=" + id : ""), 200);
    } catch (e) {
      return clean(src, 200);
    }
  }

  function send(kind, message, source, line, col) {
    var key = kind + message + source + line;
    if (sent >= MAX_PER_PAGE || seen[key]) return;
    seen[key] = true;
    sent += 1;
    var params = {
      m: clean(message, 200),
      s: sourceUrl(source),
      l: line || "",
      c: col || "",
      p: location.pathname,
      v: window.__gtmVersion || "",   // set by the GTM helper tag (see gtm-version-tag.html)
      t: kind
    };
    var query = Object.keys(params).map(function (k) {
      return k + "=" + encodeURIComponent(params[k]);
    }).join("&");
    var url = ENDPOINT + "?" + query;
    try {
      if (window.fetch) {
        fetch(url, { method: "GET", keepalive: true, credentials: "omit", cache: "no-store" });
      } else {
        new Image().src = url;
      }
    } catch (e) { /* never let the beacon itself cause an error */ }
  }

  window.addEventListener("error", function (e) {
    if (e.target && e.target !== window && (e.target.src || e.target.href)) {
      // a script, stylesheet or image failed to load
      send("resource", "Failed to load " + (e.target.tagName || "resource"), e.target.src || e.target.href, "", "");
      return;
    }
    send("error", e.message, e.filename, e.lineno, e.colno);
  }, true);

  window.addEventListener("unhandledrejection", function (e) {
    var r = e.reason || {};
    send("rejection", r.message || String(r), (r.stack || "").split("\n")[1] || "", "", "");
  });
})();
