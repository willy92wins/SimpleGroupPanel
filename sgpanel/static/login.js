"use strict";
// Lo que va detrás de # no llega al servidor y se queda por el camino al ir a Steam: se guarda para la vuelta (recoverLink, en app.js).
try {
  if (new URLSearchParams(location.hash.slice(1)).has("tab")) sessionStorage.setItem("sgp-link", location.hash);
} catch { /* Almacenamiento deshabilitado. */ }
