/* Small QR code encoder (byte mode, error correction M, versions 1-10) for the authenticator setup. No dependencies.
   QR.matrix(text[, forceMask]) -> array of rows of 0/1; QR.draw(canvas, text, px) paints it with a quiet zone. */
(function () {
  "use strict";
  // [version]: [ecc codewords per block, [blocks, data codewords per block], [blocks, data codewords per block] or null]  (level M)
  var VER = { 1: [10, [1, 16]], 2: [16, [1, 28]], 3: [26, [1, 44]], 4: [18, [2, 32]], 5: [24, [2, 43]], 6: [16, [4, 27]], 7: [18, [4, 31]],
    8: [22, [2, 38], [2, 39]], 9: [22, [3, 36], [2, 37]], 10: [26, [4, 43], [1, 44]] };
  var ALIGN = { 1: [], 2: [6, 18], 3: [6, 22], 4: [6, 26], 5: [6, 30], 6: [6, 34], 7: [6, 22, 38], 8: [6, 24, 42], 9: [6, 26, 46], 10: [6, 28, 50] };
  var EXP = [], LOG = [];
  (function () { var x = 1; for (var i = 0; i < 255; i++) { EXP[i] = x; LOG[x] = i; x <<= 1; if (x & 256) { x ^= 0x11d; } } for (i = 255; i < 512; i++) { EXP[i] = EXP[i - 255]; } })();
  function gmul(a, b) { return (a === 0 || b === 0) ? 0 : EXP[LOG[a] + LOG[b]]; }
  function rsGen(n) { var g = [1]; for (var i = 0; i < n; i++) { var next = new Array(g.length + 1).fill(0); for (var j = 0; j < g.length; j++) { next[j] ^= g[j]; next[j + 1] ^= gmul(g[j], EXP[i]); } g = next; } return g; }
  function rsRem(data, n) {
    var g = rsGen(n), res = new Array(n).fill(0);
    data.forEach(function (d) { var f = d ^ res.shift(); res.push(0); if (f) { for (var i = 0; i < n; i++) { res[i] ^= gmul(g[i + 1], f); } } });
    return res;
  }
  function utf8(s) { return Array.prototype.slice.call(new TextEncoder().encode(s)); }
  function bch(v, poly, bits) { var d = v << bits; var pl = Math.floor(Math.log2(poly)); for (var i = Math.floor(Math.log2(d || 1)); i >= pl; i--) { if (d & (1 << i)) { d ^= poly << (i - pl); } } return d; }

  function encode(text, forceMask) {
    var bytes = utf8(text), ver = 0, v;
    for (v = 1; v <= 10; v++) { var cfg0 = VER[v], cap = cfg0[1][0] * cfg0[1][1] + (cfg0[2] ? cfg0[2][0] * cfg0[2][1] : 0); if (bytes.length + 2 + (v > 9 ? 1 : 0) <= cap) { ver = v; break; } }
    if (!ver) { throw new Error("text too long for the QR code"); }
    var cfg = VER[ver], blocks = [];
    for (var gi = 1; gi < cfg.length; gi++) { for (var k = 0; k < cfg[gi][0]; k++) { blocks.push(cfg[gi][1]); } }
    var total = blocks.reduce(function (a, b) { return a + b; }, 0), bits = [];
    function put(val, n) { for (var i = n - 1; i >= 0; i--) { bits.push((val >> i) & 1); } }
    put(4, 4); put(bytes.length, ver > 9 ? 16 : 8); bytes.forEach(function (b) { put(b, 8); });
    put(0, Math.min(4, total * 8 - bits.length)); while (bits.length % 8) { bits.push(0); }
    var cw = []; for (var i = 0; i < bits.length; i += 8) { var b = 0; for (var j = 0; j < 8; j++) { b = (b << 1) | bits[i + j]; } cw.push(b); }
    for (var pad = 0; cw.length < total; pad++) { cw.push(pad % 2 ? 0x11 : 0xEC); }
    var datas = [], eccs = [], pos = 0;
    blocks.forEach(function (n) { var d = cw.slice(pos, pos + n); pos += n; datas.push(d); eccs.push(rsRem(d, cfg[0])); });
    var out = [], maxd = Math.max.apply(null, blocks);
    for (i = 0; i < maxd; i++) { datas.forEach(function (d) { if (i < d.length) { out.push(d[i]); } }); }
    for (i = 0; i < cfg[0]; i++) { eccs.forEach(function (e) { out.push(e[i]); }); }
    var stream = []; out.forEach(function (b) { for (var j = 7; j >= 0; j--) { stream.push((b >> j) & 1); } });
    if (ver >= 2 && ver <= 6) { for (i = 0; i < 7; i++) { stream.push(0); } }

    var n = ver * 4 + 17, M = [], F = [];
    for (i = 0; i < n; i++) { M.push(new Array(n).fill(0)); F.push(new Array(n).fill(false)); }
    function set(r, c, val) { if (r >= 0 && c >= 0 && r < n && c < n) { M[r][c] = val ? 1 : 0; F[r][c] = true; } }
    function finder(r, c) { for (var dr = -1; dr <= 7; dr++) { for (var dc = -1; dc <= 7; dc++) { var on = (dr >= 0 && dr <= 6 && (dc === 0 || dc === 6)) || (dc >= 0 && dc <= 6 && (dr === 0 || dr === 6)) || (dr >= 2 && dr <= 4 && dc >= 2 && dc <= 4); set(r + dr, c + dc, on); } } }
    finder(0, 0); finder(0, n - 7); finder(n - 7, 0);
    for (i = 8; i < n - 8; i++) { set(6, i, i % 2 === 0); set(i, 6, i % 2 === 0); }
    var al = ALIGN[ver];
    al.forEach(function (r) { al.forEach(function (c) {
      if ((r === 6 && c === 6) || (r === 6 && c === al[al.length - 1]) || (c === 6 && r === al[al.length - 1])) { return; }
      for (var dr = -2; dr <= 2; dr++) { for (var dc = -2; dc <= 2; dc++) { set(r + dr, c + dc, Math.max(Math.abs(dr), Math.abs(dc)) !== 1); } }
    }); });
    set(n - 8, 8, 1);
    for (i = 0; i < 9; i++) { if (!F[8][i]) { F[8][i] = true; } if (!F[i][8]) { F[i][8] = true; } }       // reserve the format areas
    for (i = 0; i < 8; i++) { F[8][n - 1 - i] = true; F[n - 1 - i][8] = true; }
    if (ver >= 7) {
      var vi = (ver << 12) | bch(ver, 0x1f25, 12);
      for (i = 0; i < 18; i++) { var bit = (vi >> i) & 1, a = n - 11 + (i % 3), bb = Math.floor(i / 3); set(a, bb, bit); set(bb, a, bit); }
    }
    // zigzag placement of the data bits
    var idx = 0, up = true, data = [];
    for (var col = n - 1; col > 0; col -= 2) {
      if (col === 6) { col--; }
      for (var t = 0; t < n; t++) {
        var r = up ? n - 1 - t : t;
        for (var cc = 0; cc < 2; cc++) { var c = col - cc; if (!F[r][c]) { data.push([r, c, idx < stream.length ? stream[idx] : 0]); idx++; } }
      }
      up = !up;
    }
    var MASKS = [function (r, c) { return (r + c) % 2 === 0; }, function (r) { return r % 2 === 0; }, function (r, c) { return c % 3 === 0; }, function (r, c) { return (r + c) % 3 === 0; },
      function (r, c) { return (Math.floor(r / 2) + Math.floor(c / 3)) % 2 === 0; }, function (r, c) { return (r * c) % 2 + (r * c) % 3 === 0; },
      function (r, c) { return ((r * c) % 2 + (r * c) % 3) % 2 === 0; }, function (r, c) { return ((r + c) % 2 + (r * c) % 3) % 2 === 0; }];
    function build(mask) {
      var G = M.map(function (row) { return row.slice(); });
      data.forEach(function (d) { G[d[0]][d[1]] = d[2] ^ (MASKS[mask](d[0], d[1]) ? 1 : 0); });
      var fi = (((0 << 3) | mask) << 10 | bch((0 << 3) | mask, 0x537, 10)) ^ 0x5412;       // level M = 00
      for (var i = 0; i < 15; i++) {
        var bit = (fi >> i) & 1;
        if (i < 6) { G[i][8] = bit; } else if (i < 8) { G[i + 1][8] = bit; } else { G[n - 15 + i][8] = bit; }
        if (i < 8) { G[8][n - 1 - i] = bit; } else if (i < 9) { G[8][15 - i] = bit; } else { G[8][14 - i] = bit; }
      }
      G[n - 8][8] = 1;
      return G;
    }
    function penalty(G) {
      var p = 0, i, j, run, k;
      for (var pass = 0; pass < 2; pass++) {
        for (i = 0; i < n; i++) {
          run = 1;
          for (j = 1; j < n; j++) { var a = pass ? G[j][i] : G[i][j], b = pass ? G[j - 1][i] : G[i][j - 1]; if (a === b) { run++; } else { if (run >= 5) { p += run - 2; } run = 1; } }
          if (run >= 5) { p += run - 2; }
        }
      }
      for (i = 0; i < n - 1; i++) { for (j = 0; j < n - 1; j++) { var s = G[i][j] + G[i + 1][j] + G[i][j + 1] + G[i + 1][j + 1]; if (s === 0 || s === 4) { p += 3; } } }
      var pat1 = [1, 0, 1, 1, 1, 0, 1, 0, 0, 0, 0], pat2 = pat1.slice().reverse();
      for (i = 0; i < n; i++) { for (j = 0; j <= n - 11; j++) {
        var h1 = true, h2 = true, v1 = true, v2 = true;
        for (k = 0; k < 11; k++) { if (G[i][j + k] !== pat1[k]) { h1 = false; } if (G[i][j + k] !== pat2[k]) { h2 = false; } if (G[j + k][i] !== pat1[k]) { v1 = false; } if (G[j + k][i] !== pat2[k]) { v2 = false; } }
        if (h1) { p += 40; } if (h2) { p += 40; } if (v1) { p += 40; } if (v2) { p += 40; }
      } }
      var dark = 0; G.forEach(function (row) { row.forEach(function (x) { dark += x; }); });
      p += Math.floor(Math.abs(dark * 20 - n * n * 10) / (n * n)) * 10;
      return p;
    }
    if (typeof forceMask === "number") { return build(forceMask); }
    var best = null, bestP = 1e9;
    for (var m = 0; m < 8; m++) { var G = build(m), pp = penalty(G); if (pp < bestP) { bestP = pp; best = G; } }
    return best;
  }
  function draw(canvas, text, px) {
    var G = encode(text), n = G.length, q = 4, size = (n + 2 * q) * (px || 4);
    canvas.width = canvas.height = size; var ctx = canvas.getContext("2d"); ctx.fillStyle = "#fff"; ctx.fillRect(0, 0, size, size); ctx.fillStyle = "#000";
    for (var r = 0; r < n; r++) { for (var c = 0; c < n; c++) { if (G[r][c]) { ctx.fillRect((c + q) * (px || 4), (r + q) * (px || 4), px || 4, px || 4); } } }
  }
  window.QR = { matrix: encode, draw: draw };
})();
