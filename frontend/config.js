/* IDCFSS website settings.

   Where does the backend (the Python server) live?

   On your own computer, or when one server hosts both the website and the API, the backend is at
   the same address as this page, so nothing needs to be set (the empty string "").

   When the website is hosted separately (for example on Vercel), it talks to the backend here.
   Change BACKEND if you move the backend to another address.
*/
(function () {
  var BACKEND = "https://idcfss-api.onrender.com";
  var local = ["localhost", "127.0.0.1", "[::1]", ""].indexOf(location.hostname) !== -1;
  window.IDCFSS_API = local ? "" : BACKEND;
})();
