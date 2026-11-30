
  // ---------------------------------------------------------------- cards: points fly in from depth
  BLD.cards = function (S) {
    const c = S.c, items = c.items, n = items.length;
    const top = heading(S, c.title, S.at(0));
    const cols = tall ? (n === 4 ? 2 : 1) : n, rows = Math.ceil(n / cols);
    const gap = 32 * u;
    const cw = (B.w - gap * (cols - 1)) / cols;
    const ch = Math.min((B.bottom - top - gap * (rows - 1)) / rows, tall ? (cols === 1 ? 300 * u : 420 * u) : 520 * u);
    const y0 = top + (B.bottom - top - (ch * rows + gap * (rows - 1))) / 2;
    const stage = S.box("left:0;top:0;width:" + px(W) + ";height:" + px(H) + ";perspective:" + px(1400 * u));
    const cards = [];
    items.forEach((it, i) => {
      const x = B.x + (i % cols) * (cw + gap), y = y0 + Math.floor(i / cols) * (ch + gap);
      const col = [P.a, P.b, P.c, P.a][i];
      const card = S.box("left:" + px(x) + ";top:" + px(y) + ";width:" + px(cw) + ";height:" + px(ch) + ";" + cardCss(), "", stage);
      const horiz = tall && cols === 1;
      const is = Math.min(ch * (horiz ? 0.42 : 0.3), 120 * u);
      const ib = S.box((horiz ? "left:" + px(28 * u) + ";top:" + px((ch - is * 1.5) / 2) : "left:" + px(28 * u) + ";top:" + px(28 * u)) + ";width:" + px(is * 1.5) + ";height:" + px(is * 1.5) + ";border-radius:" + (FL.has("hard") ? "0" : px(is * 0.4)) + ";display:flex;align-items:center;justify-content:center;background:" + rgba(col, 0.16), icon(it.icon, is, col, 2.2), card);
      const tx = horiz ? is * 1.5 + 56 * u : 28 * u, tw = cw - tx - 26 * u;
      const ts = fit(it.title, tw, (horiz ? 54 : 58) * u, 28 * u, 1);
      const tt = S.text(tx, horiz ? ch / 2 - ts * (it.desc ? 1.15 : 0.6) : is * 1.5 + 52 * u, tw, ts, "", "font-family:" + DISP + ";font-weight:800;white-space:nowrap;color:" + P.ink, card);
      tt.textContent = it.title;
      if (it.desc) {
        const ds = fit(it.desc, tw, 36 * u, 20 * u, horiz ? 1 : 3);
        const dd = S.text(tx, horiz ? ch / 2 + ts * 0.2 : is * 1.5 + 52 * u + ts * 1.45, tw, ds, "", "font-family:" + BODY + ";line-height:1.4;color:" + P.muted, card);
        dd.textContent = it.desc;
      }
      const t = S.at(i + 1);
      if (FX.depth !== false && ST.text !== "write") {
        S.tl.fromTo(card, { opacity: 0, z: -900 * u, rotationY: (i - (n - 1) / 2) * -24, rotationX: 18, y: 80 * u }, { opacity: 1, z: 0, rotationY: 0, rotationX: 0, y: 0, duration: 0.95 / Math.sqrt(E), ease: "expo.out" }, t);
      } else enterBlock(S.tl, card, t, { from: "bottom" });
      drawSvg(S.tl, ib.querySelector("svg"), t + 0.25, 0.7);
      cards.push({ card, t });
    });
    // the card being talked about is lifted
    cards.forEach((k, i) => {
      if (n < 2) return;
      S.tl.to(k.card, { scale: 1.05, duration: 0.35, ease: "back.out(2)", immediateRender: false }, k.t + 0.5);
      const next = i + 1 < n ? cards[i + 1].t + 0.4 : null;
      if (next) S.tl.to(k.card, { scale: 1, duration: 0.35, ease: "power2.out" }, next);
    });
    if (S.slam) slam(S, cards[cards.length - 1].t + 0.4);
    ambient(S);
  };

  // ---------------------------------------------------------------- timeline: the camera travels along time
  BLD.timeline = function (S) {
    const c = S.c, ev = c.events, n = ev.length;
    const top = heading(S, c.title, Math.max(0.1, S.at(0) - 0.4));
    const ct = top - 20 * u;
    const clip = S.box("left:0;top:" + px(ct) + ";width:" + px(W) + ";height:" + px(B.bottom - ct + 20 * u) + ";overflow:hidden;-webkit-mask-image:linear-gradient(" + (tall ? "180deg" : "90deg") + ", transparent 0%, #000 7%, #000 93%, transparent 100%)");
    clip.setAttribute("data-layout-allow-overflow", "");
    const world = mk("div", "", "position:absolute;left:0;top:" + px(-ct) + ";width:" + px(W) + ";height:" + px(H), "", clip);
    const gapS = tall ? Math.max((B.bottom - top) / Math.min(n, 3.4), 300 * u) : Math.max(B.w / Math.min(n, 3.6), 420 * u);
    const span = gapS * (n - 1);
    const vis = tall ? B.bottom - top : B.w;
    const pan = span > vis * 0.8;
    const origin = tall ? (pan ? top + vis * 0.32 : top + (vis - span) / 2) : (pan ? B.x + vis * 0.25 : B.x + (vis - span) / 2);
    const axis = tall ? B.x + B.w * 0.18 : top + (B.bottom - top) * 0.52;
    const P0 = (i) => (tall ? [axis, origin + i * gapS] : [origin + i * gapS, axis]);
    const lineLen = span + gapS * 0.6;
    const track = S.box((tall ? "left:" + px(axis - 3 * u) + ";top:" + px(origin - gapS * 0.3) + ";width:" + px(6 * u) + ";height:" + px(lineLen) : "top:" + px(axis - 3 * u) + ";left:" + px(origin - gapS * 0.3) + ";height:" + px(6 * u) + ";width:" + px(lineLen)) + ";background:" + rgba(P.ink, 0.12) + ";border-radius:" + px(3 * u),
      '<div style="width:100%;height:100%;border-radius:inherit;background:linear-gradient(' + (tall ? "180deg" : "90deg") + "," + P.a + "," + P.b + ");transform-origin:0 0" + (FL.has("glow") ? ";box-shadow:0 0 " + px(16 * u) + " " + P.a : "") + '"></div>', world);
    S.tl.set(track.firstChild, tall ? { scaleY: 0 } : { scaleX: 0 }, 0);
    S.tl.fromTo(track, { opacity: 0 }, { opacity: 1, duration: 0.4 }, Math.max(0, S.at(0) - 0.4));
    ev.forEach((e, i) => {
      const [x, y] = P0(i);
      const t = S.at(i);
      const dot = S.box("left:" + px(x - 18 * u) + ";top:" + px(y - 18 * u) + ";width:" + px(36 * u) + ";height:" + px(36 * u) + ";border-radius:" + (FL.has("hard") ? "0" : "50%") + ";background:" + P.a + ";border:" + px(6 * u) + " solid " + (ST.dark ? P.bg : "#fff") + (FL.has("glow") ? ";box-shadow:0 0 " + px(24 * u) + " " + P.a : ""), "", world);
      const tsz = fit(e.time, tall ? B.w * 0.55 : gapS * 0.85, (tall ? 64 : 70) * u, 30 * u, 1);
      const lsz = fit(e.label, tall ? B.w * 0.62 : gapS * 0.88, 40 * u, 22 * u, tall ? 1 : 2);
      const tm = S.text(tall ? x + 50 * u : x - gapS * 0.43, tall ? y - tsz * 0.95 : y - tsz * 1.55 - 26 * u, tall ? B.w * 0.65 : gapS * 0.86, tsz, "", "font-family:" + NUMF + ";font-weight:800;white-space:nowrap;text-align:" + (tall ? "left" : "center") + ";color:" + P.a + ";" + glow(P.a, 0.7), world);
      tm.textContent = e.time;
      const lb = S.text(tall ? x + 50 * u : x - gapS * 0.44, tall ? y + 10 * u : y + 40 * u, tall ? B.w * 0.68 : gapS * 0.88, lsz, "", "font-family:" + BODY + ";font-weight:700;line-height:1.3;text-align:" + (tall ? "left" : "center") + ";color:" + P.ink, world);
      lb.textContent = e.label;
      const frac = (i * gapS + gapS * 0.3) / lineLen;
      S.tl.to(track.firstChild, tall ? { scaleY: frac, duration: 0.6, ease: "power2.inOut" } : { scaleX: frac, duration: 0.6, ease: "power2.inOut" }, t - 0.45);
      if (pan) {
        const target = tall ? -(y - (top + vis * 0.42)) : -(x - (B.x + vis * 0.5));
        const lim = tall ? -(span - vis * 0.55) : -(span - vis * 0.5);
        const v = Math.min(0, Math.max(lim, target));
        S.tl.to(world, tall ? { y: v, duration: 0.85, ease: "power3.inOut" } : { x: v, duration: 0.85, ease: "power3.inOut" }, t - 0.5);
      }
      S.tl.fromTo(dot, { scale: 0 }, { scale: 1, duration: 0.45, ease: "back.out(3)" }, t);
      ring(S.tl, world, x, y, t + 0.05, P.a, 120 * u);
      S.tl.fromTo(tm, { opacity: 0, y: tall ? 0 : 30 * u, x: tall ? -30 * u : 0 }, { opacity: 1, y: 0, x: 0, duration: 0.5, ease: "power3.out" }, t + 0.05);
      S.tl.fromTo(lb, { opacity: 0, y: 20 * u }, { opacity: 1, y: 0, duration: 0.5, ease: "power3.out" }, t + 0.18);
    });
    if (S.slam) slam(S, S.at(n - 1) + 0.1);
  };

  // ---------------------------------------------------------------- product: a device drawn in code
  function drawUI(S, scr, w, h, kind, t) {
    const col = [P.a, P.b, P.c];
    const sub = (css, html) => mk("div", "", "position:absolute;" + css, html || "", scr);
    const lt = ST.dark ? rgba("#ffffff", 0.08) : rgba("#000000", 0.06);
    const els = [];
    if (kind === "chat") {
      const msgs = [[0, 0.62], [1, 0.48], [0, 0.7], [1, 0.38]];
      msgs.forEach(([me, f], i) => {
        const bw = w * f, bh = h * 0.13;
        const b = sub((me ? "right:" : "left:") + px(w * 0.06) + ";top:" + px(h * (0.08 + i * 0.21)) + ";width:" + px(bw) + ";height:" + px(bh) + ";border-radius:" + px(bh * 0.4) + ";background:" + (me ? P.a : lt) + ";padding:" + px(bh * 0.25),
          '<div style="height:' + px(bh * 0.16) + ";width:80%;border-radius:4px;background:" + (me ? rgba("#ffffff", 0.75) : rgba(P.ink, 0.4)) + '"></div><div style="margin-top:' + px(bh * 0.14) + ";height:" + px(bh * 0.16) + ";width:55%;border-radius:4px;background:" + (me ? rgba("#ffffff", 0.5) : rgba(P.ink, 0.25)) + '"></div>');
        S.tl.fromTo(b, { opacity: 0, y: 30 * u, scale: 0.8 }, { opacity: 1, y: 0, scale: 1, duration: 0.45, ease: "back.out(2)" }, t + 0.5 + i * 0.45);
      });
      return;
    }
    if (kind === "dashboard" || kind === "web") {
      const side = kind === "dashboard" ? w * 0.18 : 0;
      if (side) {
        sub("left:0;top:0;bottom:0;width:" + px(side) + ";background:" + lt);
        for (let i = 0; i < 5; i++) els.push(sub("left:" + px(side * 0.15) + ";top:" + px(h * (0.1 + i * 0.1)) + ";width:" + px(side * (i ? 0.6 : 0.7)) + ";height:" + px(h * 0.035) + ";border-radius:4px;background:" + (i ? rgba(P.ink, 0.2) : P.a)));
      }
      const x0 = side + w * 0.04, ww = w - x0 - w * 0.04;
      for (let i = 0; i < 3; i++) {
        const tile = sub("left:" + px(x0 + (ww / 3) * i) + ";top:" + px(h * 0.07) + ";width:" + px(ww / 3 - w * 0.02) + ";height:" + px(h * 0.22) + ";border-radius:" + px(10 * u) + ";background:" + lt,
          '<div style="position:absolute;left:12%;top:18%;width:40%;height:12%;border-radius:4px;background:' + rgba(P.ink, 0.25) + '"></div><div class="kv" style="position:absolute;left:12%;top:42%;font:800 ' + px(h * 0.085) + "/1 " + NUMF + ";color:" + col[i] + '">0</div>');
        els.push(tile);
        countUp(S.tl, tile.querySelector(".kv"), [128, 96, 3.6][i], t + 0.7 + i * 0.12, 1.2, i === 2 ? 1 : 0);
      }
      const cw = ww * 0.62, chh = h * 0.56, cy0 = h * 0.36;
      const pts = [];
      for (let k = 0; k <= 8; k++) pts.push([k * (cw / 8), chh * (0.85 - 0.6 * (k / 8) - 0.12 * Math.sin(k * 1.7))]);
      const d = pts.map((p, k) => (k ? "L" : "M") + p[0].toFixed(1) + " " + p[1].toFixed(1)).join(" ");
      const chart = sub("left:" + px(x0) + ";top:" + px(cy0) + ";width:" + px(cw) + ";height:" + px(chh) + ";border-radius:" + px(10 * u) + ";background:" + lt,
        '<svg width="' + cw + '" height="' + chh + '" style="position:absolute;left:0;top:0"><path pathLength="1" d="' + d + '" fill="none" stroke="' + P.a + '" stroke-width="' + 4 * u + '" stroke-linecap="round" stroke-linejoin="round" style="' + (FL.has("glow") ? "filter:drop-shadow(0 0 6px " + P.a + ")" : "") + '"/></svg>');
      drawSvg(S.tl, chart.querySelector("svg"), t + 0.8, 1.3);
      const bx = x0 + cw + w * 0.03, bw = ww - cw - w * 0.03;
      for (let k = 0; k < 4; k++) {
        const bh = chh * (0.3 + 0.17 * k);
        const b = sub("left:" + px(bx + (bw / 4) * k + bw * 0.04) + ";top:" + px(cy0 + chh - bh) + ";width:" + px(bw / 4 - bw * 0.08) + ";height:" + px(bh) + ";border-radius:" + px(6 * u) + " " + px(6 * u) + " 0 0;transform-origin:50% 100%;background:" + col[k % 3]);
        S.tl.fromTo(b, { scaleY: 0 }, { scaleY: 1, duration: 0.7, ease: "back.out(1.6)" }, t + 0.9 + k * 0.1);
      }
      S.tl.fromTo(els, { opacity: 0, y: 16 * u }, { opacity: 1, y: 0, duration: 0.45, stagger: 0.06, ease: "power2.out" }, t + 0.45);
      return;
    }
    // mobile app screen
    sub("left:0;top:0;width:100%;height:" + px(h * 0.12) + ";background:" + P.a);
    els.push(sub("left:" + px(w * 0.08) + ";top:" + px(h * 0.045) + ";width:" + px(w * 0.4) + ";height:" + px(h * 0.03) + ";border-radius:4px;background:" + rgba("#ffffff", 0.8)));
    for (let i = 0; i < 4; i++) {
      const card = sub("left:" + px(w * 0.07) + ";top:" + px(h * (0.16 + i * 0.17)) + ";width:" + px(w * 0.86) + ";height:" + px(h * 0.14) + ";border-radius:" + px(12 * u) + ";background:" + lt,
        '<div style="position:absolute;left:6%;top:22%;width:' + px(h * 0.08) + ";height:" + px(h * 0.08) + ";border-radius:30%;background:" + col[i % 3] + '"></div><div style="position:absolute;left:34%;top:30%;width:50%;height:14%;border-radius:4px;background:' + rgba(P.ink, 0.35) + '"></div><div style="position:absolute;left:34%;top:58%;width:34%;height:12%;border-radius:4px;background:' + rgba(P.ink, 0.2) + '"></div>');
      els.push(card);
    }
    els.push(sub("left:" + px(w * 0.2) + ";top:" + px(h * 0.86) + ";width:" + px(w * 0.6) + ";height:" + px(h * 0.07) + ";border-radius:" + px(h * 0.035) + ";background:" + P.a));
    S.tl.fromTo(els, { opacity: 0, x: 40 * u }, { opacity: 1, x: 0, duration: 0.45, stagger: 0.09, ease: "back.out(1.6)" }, t + 0.5);
  }

  BLD.product = function (S) {
    const c = S.c, t0 = S.at(0), calls = c.callouts, n = calls.length;
    const phone = tall || c.ui === "mobile";
    const ns = fit(c.name, B.w * 0.9, (tall ? 84 : 76) * u, 36 * u, 1);
    const tgs = c.tagline ? fit(c.tagline, B.w * 0.85, 36 * u, 22 * u, 1) : 0;
    const head = S.text(B.x, B.y, B.w, ns, "", "font-family:" + DISP + ";font-weight:900;white-space:nowrap;text-align:center;color:" + P.ink + ";" + glow(P.a));
    enterText(S.tl, head, c.name, Math.max(0.1, t0 - 0.35), { cursor: false, T: S.T });
    if (c.tagline) {
      const tg = S.text(B.x, B.y + ns * 1.25, B.w, tgs, "", "font-family:" + BODY + ";white-space:nowrap;text-align:center;color:" + P.muted);
      tg.textContent = c.tagline;
      S.tl.fromTo(tg, { opacity: 0, y: 16 * u }, { opacity: 1, y: 0, duration: 0.6, ease: "power2.out" }, t0 + 0.2);
    }
    const top = B.y + ns * 1.25 + (tgs ? tgs * 1.6 : 0) + 30 * u;
    const avail = B.bottom - top;
    let dw, dh;
    if (phone) { dh = Math.min(avail, B.w * 1.2); dw = dh * 0.5; }
    else { dw = Math.min(B.w * (n ? 0.6 : 0.78), avail * 1.6); dh = dw * 0.62; }
    const dx = B.cx - dw / 2, dy = top + (avail - dh) / 2;
    const stage = S.box("left:0;top:0;width:" + px(W) + ";height:" + px(H) + ";perspective:" + px(1600 * u));
    const dev = S.box("left:" + px(dx) + ";top:" + px(dy) + ";width:" + px(dw) + ";height:" + px(dh) + ";border-radius:" + px(phone ? dw * 0.12 : 18 * u) + ";background:" + (ST.dark ? "#0c1222" : "#1b1d24") + ";padding:" + px(phone ? dw * 0.04 : 12 * u) + ";box-shadow:0 " + px(40 * u) + " " + px(90 * u) + " " + rgba("#000000", 0.45) + (FL.has("glow") ? ", 0 0 " + px(60 * u) + " " + rgba(P.a, 0.35) : ""), "", stage);
    const bar = phone ? 0 : dh * 0.07;
    if (bar) {
      const tb = S.box("left:" + px(12 * u) + ";right:" + px(12 * u) + ";top:" + px(12 * u) + ";height:" + px(bar) + ";display:flex;align-items:center;gap:" + px(8 * u) + ";padding-left:" + px(14 * u), "", dev);
      tb.innerHTML = ["#ff5f57", "#febc2e", "#28c840"].map((k) => '<span style="width:' + px(bar * 0.36) + ";height:" + px(bar * 0.36) + ";border-radius:50%;background:" + k + '"></span>').join("") + '<span style="margin-left:' + px(20 * u) + ";flex:0 0 40%;height:" + px(bar * 0.5) + ";border-radius:" + px(bar * 0.25) + ';background:rgba(255,255,255,0.12)"></span>';
    }
    const sw = dw - (phone ? dw * 0.08 : 24 * u), sh = dh - (phone ? dw * 0.08 : 24 * u) - bar;
    const scr = S.box("left:" + px(phone ? dw * 0.04 : 12 * u) + ";top:" + px((phone ? dw * 0.04 : 12 * u) + bar) + ";width:" + px(sw) + ";height:" + px(sh) + ";overflow:hidden;border-radius:" + px(phone ? dw * 0.08 : 8 * u) + ";background:" + (ST.dark ? P.bg2 : "#ffffff"), "", dev);
    S.tl.fromTo(dev, { opacity: 0, rotationX: 32, rotationY: phone ? -20 : -14, y: 160 * u, scale: 0.86 }, { opacity: 1, rotationX: 0, rotationY: 0, y: 0, scale: 1, duration: 1.25 / Math.sqrt(E), ease: "expo.out" }, t0);
    drawUI(S, scr, sw, sh, phone ? (c.ui === "chat" ? "chat" : "mobile") : c.ui === "mobile" ? "dashboard" : c.ui, t0);
    sheen(S.tl, stage, { x: dx, y: dy, w: dw, h: dh }, t0 + 1.4);
    if (S.slam) slam(S, t0 + 0.5);
    // callouts around the device
    calls.forEach((txt, i) => {
      const right = i % 2 === 1;
      const fs = fit(txt, (W - dw) / 2 - 60 * u, 38 * u, 20 * u, 1);
      const w = units(txt) * fs + fs * 1.8;
      const yy = dy + dh * (0.18 + 0.64 * (Math.floor(i / 2) / Math.max(1, Math.ceil(n / 2) - 1 || 1))) + (right ? dh * 0.12 : 0);
      const ax = right ? dx + dw * 0.86 : dx + dw * 0.14;
      let px0 = right ? Math.min(W - MX * 0.6 - w, dx + dw + 40 * u) : Math.max(MX * 0.6, dx - 40 * u - w);
      if (tall) px0 = right ? W - MX * 0.5 - w : MX * 0.5;
      const pill = S.box("left:" + px(px0) + ";top:" + px(yy - fs * 0.95) + ";width:" + px(w) + ";height:" + px(fs * 1.9) + ";display:flex;align-items:center;justify-content:center;white-space:nowrap;z-index:4;" +
        "background:" + P.a + ";color:" + (ST.dark ? P.bg : "#ffffff") + ";font:800 " + px(fs) + "/1 " + DISP + ";border-radius:" + (FL.has("hard") ? "0" : px(fs)) + (FL.has("glow") ? ";box-shadow:0 0 " + px(26 * u) + " " + rgba(P.a, 0.7) : "") + (ST.bg === "memphis" ? ";border:" + px(3 * u) + " solid #151515" : ""), esc(txt));
      const x1 = right ? px0 : px0 + w, len = Math.abs(x1 - ax);
      const ln = S.box("left:" + px(Math.min(ax, x1)) + ";top:" + px(yy - 1.5 * u) + ";width:" + px(len) + ";height:" + px(3 * u) + ";background:" + P.a + ";transform-origin:" + (right ? "0" : "100%") + " 50%;z-index:3");
      const dot = S.box("left:" + px(ax - 9 * u) + ";top:" + px(yy - 9 * u) + ";width:" + px(18 * u) + ";height:" + px(18 * u) + ";border-radius:50%;background:#fff;border:" + px(4 * u) + " solid " + P.a + ";z-index:3");
      const t = S.at(i + 1);
      S.tl.fromTo(dot, { scale: 0 }, { scale: 1, duration: 0.3, ease: "back.out(3)" }, t - 0.15);
      ring(S.tl, S.cam, ax, yy, t - 0.1, P.a, 80 * u);
      S.tl.fromTo(ln, { scaleX: 0 }, { scaleX: 1, duration: 0.35, ease: "power2.out" }, t - 0.05);
      enterBlock(S.tl, pill, t + 0.2, { kind: "pop", rot: right ? 6 : -6 });
    });
    if (FX.camera !== false) S.tl.fromTo(S.cam, { scale: 1 }, { scale: 1 + 0.07 * E, duration: Math.max(1, S.T), ease: "sine.inOut" }, 0);
  };

  // ---------------------------------------------------------------- cta: logo lockup and call to action
  BLD.cta = function (S) {
    const c = S.c, t0 = S.at(0), t1 = S.at(1), t2 = S.at(2);
    const latin = /^[A-Za-z]/.test(c.brand);
    const mark = latin ? c.brand.replace(/[^A-Za-z0-9]/g, "").slice(0, 2).toUpperCase() : c.brand.slice(0, 1);
    const ls = Math.min(B.h * (tall ? 0.22 : 0.3), 260 * u);
    const bs = fit(c.brand, tall ? B.w * 0.9 : B.w * 0.55, (tall ? 104 : 116) * u, 44 * u, 1);
    const ss = c.slogan ? fit(c.slogan, B.w * 0.86, 46 * u, 24 * u, 1) : 0;
    const as = c.action ? Math.min(44 * u, fit(c.action, B.w * 0.5, 44 * u, 24 * u, 1)) : 0;
    const lockW = tall ? Math.max(ls, units(c.brand) * bs) : ls + 40 * u + units(c.brand) * bs;
    const lockH = tall ? ls + 30 * u + bs * 1.2 : Math.max(ls, bs * 1.2);
    const hBlock = lockH + (ss ? ss * 2.6 : 0) + (as ? as * 3.2 : 0) + (c.url ? 60 * u : 0);
    let y = B.cy - hBlock / 2;
    const lx = tall ? B.cx - ls / 2 : B.cx - lockW / 2, ly = tall ? y : y + (lockH - ls) / 2;
    const logo = S.box("left:" + px(lx) + ";top:" + px(ly) + ";width:" + px(ls) + ";height:" + px(ls));
    const q = ls / 2, rad = FL.has("hard") ? 0 : ls * 0.24;
    const quads = [[0, 0, rad + "px 0 0 0"], [q, 0, "0 " + rad + "px 0 0"], [0, q, "0 0 0 " + rad + "px"], [q, q, "0 0 " + rad + "px 0"]].map(([x, yy, br], k) =>
      mk("div", "", "position:absolute;left:" + px(x) + ";top:" + px(yy) + ";width:" + px(q + 0.5) + ";height:" + px(q + 0.5) + ";border-radius:" + br + ";background:" + [P.a, P.b, P.b, P.a][k], "", logo));
    const glyph = mk("div", "", "position:absolute;inset:0;display:flex;align-items:center;justify-content:center;font:900 " + px(ls * (mark.length > 1 ? 0.4 : 0.52)) + "/1 " + DISP + ";color:#ffffff;opacity:0", esc(mark), logo);
    const R = rng(3);
    quads.forEach((qd, k) => {
      const a = (k * Math.PI) / 2 + Math.PI / 4;
      S.tl.fromTo(qd, { x: Math.cos(a) * 260 * u * E, y: Math.sin(a) * 260 * u * E, rotation: (R() - 0.5) * 220, opacity: 0, scale: 0.4 }, { x: 0, y: 0, rotation: 0, opacity: 1, scale: 1, duration: 0.75, ease: "expo.out" }, t0 + k * 0.05);
    });
    S.tl.fromTo(glyph, { opacity: 0, scale: 1.8 }, { opacity: 1, scale: 1, duration: 0.45, ease: "back.out(2)" }, t0 + 0.55);
    if (FL.has("glow")) S.tl.fromTo(logo, { filter: "drop-shadow(0 0 0px " + P.a + ")" }, { filter: "drop-shadow(0 0 " + px(30 * u) + " " + P.a + ")", duration: 0.6, immediateRender: false }, t0 + 0.6);
    ring(S.tl, S.cam, lx + ls / 2, ly + ls / 2, t0 + 0.6, P.a, ls * 1.3);
    burst(S.tl, S.cam, lx + ls / 2, ly + ls / 2, t0 + 0.62, P.b, 22, ls * 1.6);
    if (S.slam) slam(S, t0 + 0.6);
    const bx = tall ? B.x : lx + ls + 40 * u, by = tall ? ly + ls + 30 * u : y + (lockH - bs * 1.2) / 2;
    const bn = S.text(bx, by, tall ? B.w : units(c.brand) * bs + 20 * u, bs, "", "font-family:" + DISP + ";font-weight:900;white-space:nowrap;text-align:" + (tall ? "center" : "left") + ";color:" + P.ink + ";" + glow(P.a));
    enterText(S.tl, bn, c.brand, t0 + 0.55, { cursor: false, T: S.T, kind: ST.text === "flicker" ? "flicker" : "mask" });
    y += lockH + (ss ? ss * 0.9 : 30 * u);
    if (c.slogan) {
      const sl = S.text(B.x, y, B.w, ss, "", "font-family:" + BODY + ";font-weight:600;white-space:nowrap;text-align:center;color:" + P.muted + ";letter-spacing:0.08em");
      enterText(S.tl, sl, c.slogan, Math.max(t1, t0 + 1.1), { cursor: false, T: S.T, kind: ST.text === "flicker" ? "blur" : ST.text, stagger: 0.03 });
      y += ss * 1.7;
    }
    if (c.action) {
      const bw = units(c.action) * as + as * 2.4, bh = as * 2.1;
      const btn = S.box("left:" + px(B.cx - bw / 2) + ";top:" + px(y + as * 0.5) + ";width:" + px(bw) + ";height:" + px(bh) + ";display:flex;align-items:center;justify-content:center;white-space:nowrap;font:800 " + px(as) + "/1 " + DISP + ";color:" + (ST.dark ? P.bg : "#ffffff") +
        ";background:" + P.a + ";border-radius:" + (FL.has("hard") ? "0" : px(bh / 2)) + (FL.has("glow") ? ";box-shadow:0 0 " + px(30 * u) + " " + rgba(P.a, 0.7) : "") + (ST.bg === "memphis" ? ";border:" + px(4 * u) + " solid #151515;box-shadow:" + px(6 * u) + " " + px(6 * u) + " 0 #151515" : ""), esc(c.action));
      const tb = Math.max(t2, t0 + 1.6);
      enterBlock(S.tl, btn, tb, { kind: "pop", rot: 0 });
      const k = Math.max(0, Math.floor((S.T - tb - 0.8) / 1.0));
      for (let i = 0; i < Math.min(k, 6); i++) ring(S.tl, S.cam, B.cx, y + as * 0.5 + bh / 2, tb + 0.6 + i * 1.0, P.a, bw * 0.9);
      S.tl.to(btn, { scale: 1.06, duration: 0.5, ease: "sine.inOut", yoyo: true, repeat: Math.max(0, Math.min(10, Math.floor((S.T - tb - 0.8) / 0.5) - 1)) }, tb + 0.7);
      y += bh + as;
    }
    if (c.url) {
      const ul = S.text(B.x, y + 20 * u, B.w, 28 * u, "", "font-family:" + NUMF + ";white-space:nowrap;text-align:center;letter-spacing:0.1em;color:" + P.muted);
      ul.textContent = c.url;
      S.tl.fromTo(ul, { opacity: 0 }, { opacity: 1, duration: 0.6 }, Math.max(t2, t0 + 1.6) + 0.3);
    }
    sheen(S.tl, S.cam, { x: Math.min(lx, bx), y: Math.min(ly, by), w: tall ? B.w : lockW, h: lockH }, t0 + 1.4);
    ambient(S);
  };
