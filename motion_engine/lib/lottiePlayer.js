(function (global) {
  "use strict";

  var READY_PROMISES = (global.__LOTTIE_READY_PROMISES__ = global.__LOTTIE_READY_PROMISES__ || []);

  function isDotLottie(src) {
    var clean = String(src || "").split("?")[0].split("#")[0].toLowerCase();
    return clean.endsWith(".lottie");
  }

  function applyAccentHook(container, accentColor) {
    if (!container || !accentColor) return;
    container.style.setProperty("--lottie-accent", accentColor);
    container.style.filter = "drop-shadow(0 6px 18px rgba(0,0,0,0.35))";
  }

  function mountSyncedLottie(opts) {
    opts = opts || {};
    var container = opts.container;
    var src = opts.src;
    var timeline = opts.timeline;
    var startTime = Number(opts.startTime || 0);
    var duration = Math.max(0.2, Number(opts.duration || 4));
    var loop = opts.loop !== false;
    var speed = Math.max(0.1, Number(opts.speed || 1));
    var onFallback = typeof opts.onFallback === "function" ? opts.onFallback : function () {};

    if (!container || !src) {
      onFallback();
      return Promise.resolve(null);
    }

    applyAccentHook(container, opts.accentColor);

    var p = new Promise(function (resolve) {
      var settled = false;
      var failTimer = setTimeout(function () {
        if (!settled) {
          settled = true;
          onFallback();
          resolve(null);
        }
      }, 3000);

      function finish(instance, totalFrames, scrubFn) {
        if (settled) return;
        settled = true;
        clearTimeout(failTimer);

        var maxFrame = Math.max(1, Number(totalFrames || 60));
        var proxy = { p: 0 };

        function syncFrame() {
          var raw = proxy.p * speed;
          var norm = loop ? (raw % 1) : Math.min(1, Math.max(0, raw));
          var frame = Math.min(maxFrame - 1, Math.max(0, norm * (maxFrame - 1)));
          scrubFn(frame);
        }

        syncFrame();
        if (timeline && typeof timeline.to === "function") {
          timeline.to(
            proxy,
            {
              p: 1,
              duration: duration,
              ease: "none",
              onUpdate: syncFrame,
            },
            startTime
          );
        }
        resolve(instance);
      }

      function fail() {
        if (settled) return;
        settled = true;
        clearTimeout(failTimer);
        onFallback();
        resolve(null);
      }

      try {
        if (isDotLottie(src)) {
          var mountDotLottie = function (DotLottieCtor) {
            if (!DotLottieCtor) {
              fail();
              return;
            }
            container.innerHTML = '<canvas style="width:100%;height:100%;display:block;"></canvas>';
            var canvas = container.querySelector("canvas");
            var dl = new DotLottieCtor({
              canvas: canvas,
              src: src,
              autoplay: false,
              loop: false,
            });
            if (typeof dl.addEventListener === "function") {
              dl.addEventListener("load", function () {
                finish(dl, dl.totalFrames || 60, function (f) {
                  if (typeof dl.setFrame === "function") dl.setFrame(f);
                });
              });
              dl.addEventListener("loadError", fail);
            } else {
              fail();
            }
          };

          var DotLottieCtor =
            global.DotLottie ||
            (global.dotlottie && global.dotlottie.DotLottie) ||
            null;
          if (DotLottieCtor) {
            mountDotLottie(DotLottieCtor);
          } else {
            import("../node_modules/@lottiefiles/dotlottie-web/dist/index.js")
              .then(function (mod) {
                mountDotLottie((mod && mod.DotLottie) || null);
              })
              .catch(fail);
          }
        } else {
          if (!global.lottie || typeof global.lottie.loadAnimation !== "function") {
            fail();
            return;
          }
          container.innerHTML = "";
          var anim = global.lottie.loadAnimation({
            container: container,
            renderer: "svg",
            loop: false,
            autoplay: false,
            path: src,
          });
          anim.addEventListener("DOMLoaded", function () {
            finish(anim, anim.totalFrames || 60, function (f) {
              anim.goToAndStop(f, true);
            });
          });
          anim.addEventListener("data_failed", fail);
          anim.addEventListener("error", fail);
        }
      } catch (_err) {
        fail();
      }
    });

    READY_PROMISES.push(p);
    return p;
  }

  global.mountSyncedLottie = mountSyncedLottie;
  global.__waitForLotties = function () {
    return Promise.all(READY_PROMISES.slice());
  };
})(window);
