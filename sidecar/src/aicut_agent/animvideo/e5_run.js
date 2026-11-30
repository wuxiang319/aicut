
  // ---------------------------------------------------------------- run
  AE.custom = function (id, fn) { AE.customs[id] = fn; };
  AE.errors = [];

  AE.run = function () {
    const renderBg = buildBackground();
    const t0 = F.t0 || 0, total = F.total;
    const proxy = { t: 0 };
    renderBg(t0);
    tl.to(proxy, { t: total, duration: total, ease: "none", onUpdate: () => renderBg(t0 + proxy.t) }, 0);
    const scenes = [];
    F.shots.forEach((sh) => {
      const el = document.getElementById(sh.id);
      const scene = el.querySelector(".scene"), shake = el.querySelector(".shake"), cam = el.querySelector(".cam");
      const make = () => ctx({ tl: gsap.timeline(), el, scene, shake, cam, $: gsap.utils.selector(el), T: sh.T, W, H, u, P, B,
        cues: sh.cues || [], beats: sh.beats || [], c: sh.content || {}, shot: sh, idx: sh.idx || 0, total: F.count || 1,
        slam: !!sh.slam, ST, FL, FX, E, tall, wide, AE });
      let S = make();
      const custom = AE.customs[sh.id];
      try {
        (custom || AE.builders[sh.type] || AE.builders.hook)(S);
      } catch (e) {
        AE.errors.push(sh.id + ": " + (e && e.message ? e.message : e));
        console.error("AE shot " + sh.id + " failed: " + (e && e.stack ? e.stack : e));
        if (!custom || F.strict) throw e;
        cam.innerHTML = "";
        S = make();
        (AE.builders[sh.type] || AE.builders.hook)(S);
      }
      tl.add(S.tl, sh.start);
      scenes.push(scene);
    });
    F.shots.forEach((sh, i) => {
      if (F.mode === "film") {
        if (sh.tin) cutFx(sh.tin.kind, sh.tin.d, sh.start, i > 0 ? scenes[i - 1] : null, scenes[i]);
      } else {
        if (sh.tin) cutFx(sh.tin.kind, sh.tin.d, sh.start, null, scenes[i]);
        if (sh.tout) cutFx(sh.tout.kind, sh.tout.d, sh.start + sh.T, scenes[i], null);
      }
    });
    window.__timelines = window.__timelines || {};
    window.__timelines["main"] = tl;
  };
