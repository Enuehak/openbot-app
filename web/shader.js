/* openbot.ink — sunset above the cloud sea
   One WebGL2 full-screen pass: a low sun with bloom and god rays, a perspective
   cloud sea with soft volumetric tops, ridge silhouettes, high cirrus, stars and motes.
   Internal resolution scales with the device and steps down if frames drop. */

const VERT = `#version 300 es
precision highp float;
in vec2 aPos;
out vec2 vUv;
void main(){ vUv = aPos * .5 + .5; gl_Position = vec4(aPos, 0., 1.); }`;

const FRAG = `#version 300 es
precision highp float;
in vec2 vUv;
out vec4 outColor;
uniform vec2  uRes;
uniform float uTime;
uniform vec2  uPointer;

const float HORIZON = -0.095;

float hash21(vec2 p){ p = fract(p * vec2(123.34, 456.21)); p += dot(p, p + 45.32); return fract(p.x * p.y); }

float vnoise(vec2 p){
  vec2 i = floor(p), f = fract(p);
  vec2 u = f * f * (3. - 2. * f);
  float a = hash21(i), b = hash21(i + vec2(1., 0.)), c = hash21(i + vec2(0., 1.)), d = hash21(i + vec2(1., 1.));
  return mix(mix(a, b, u.x), mix(c, d, u.x), u.y);
}

float fbm(vec2 p, int oct){
  float v = 0., a = .5;
  mat2 R = mat2(.80, .60, -.60, .80);
  for (int i = 0; i < 7; i++){
    if (i >= oct) break;
    v += a * vnoise(p);
    p = R * p * 2.03 + vec2(11.7, 3.1);
    a *= .5;
  }
  return v;
}

float cloudField(vec2 p, float sx, float sy, vec2 drift, float seed, int oct, float warpAmt){
  vec2 q = vec2(p.x * sx, p.y * sy) + drift + vec2(seed, seed * 1.7);
  vec2 w = vec2(fbm(q * .55, 2), fbm(q * .55 + vec2(4.7, 8.3), 2));
  return fbm(q + warpAmt * (w - .5), oct);
}

vec3 cloudShade(float d, float sunAmt){
  float rim = exp(-abs(d - .545) * 34.);
  float body = smoothstep(.545, .82, d);
  vec3 darkC = mix(vec3(.014, .011, .024), vec3(.075, .034, .040), sunAmt);
  vec3 litC  = mix(vec3(.24, .13, .16), vec3(1.15, .53, .26), pow(sunAmt, .8));
  vec3 c = mix(darkC, litC, pow(sunAmt, .65) * (1. - body * .58));
  c += vec3(1.55, .86, .48) * rim * sunAmt * 1.05;
  c *= (.52 + .48 * body);
  return c;
}

vec3 aces(vec3 x){
  return clamp((x * (2.51 * x + .03)) / (x * (2.43 * x + .59) + .14), 0., 1.);
}

/* One puff cloud band. Returns rgb + alpha. */
vec4 cloudBand(vec2 p, vec2 sunPos, float scale, float yShift, float seed, float thr, float gain){
  float band = smoothstep(HORIZON - .012, HORIZON + .020, p.y + yShift) * (1. - smoothstep(HORIZON + .075, HORIZON + .150, p.y + yShift));
  vec2 cp = vec2(p.x * 4.30, (p.y + yShift - HORIZON) * 7.6) * scale + vec2(uTime * .022, 0.) + vec2(seed, seed * 1.3);
  float mass = fbm(cp * .58 + 4.2, 4);
  float mask = smoothstep(.10, .38, mass);

  vec2 sp = cp * 1.30;
  vec2 ip = floor(sp), fp = fract(sp);
  float md = 9.; vec2 best = vec2(0.);
  for (int y = -1; y <= 1; y++){
    for (int x = -1; x <= 1; x++){
      vec2 g = vec2(float(x), float(y));
      vec2 o = vec2(hash21(ip + g), hash21(ip + g + vec2(7.7, 3.1)));
      vec2 r = g + o - fp;
      float d = dot(r, r);
      if (d < md){ md = d; best = r; }
    }
  }
  float puff = 1. - sqrt(md);
  float detailF = fbm(sp * 3.1 + 9.1, 3);
  float height = puff * .54 + mass * .26 + (detailF - .5) * .38;

  vec3 nrm = normalize(vec3(-best * 1.6, .90));
  float ndl = clamp(dot(nrm, normalize(vec3(.34, .52, .78))), 0., 1.);
  float prox = exp(-length((p - sunPos) * vec2(.95, 1.60)) * 2.35);

  float body = smoothstep(.26, .86, height);
  float topLight = smoothstep(.30, .95, ndl) * (.30 + .70 * body);
  float edge = smoothstep(.500, .545, height) * (1. - smoothstep(.60, .78, height));
  vec3 bodyC = mix(vec3(.011, .011, .028), vec3(.15, .065, .055), pow(prox, .9));
  vec3 rimC  = mix(vec3(.42, .31, .38), vec3(1.65, .96, .60), pow(prox, .70));
  vec3 cc = mix(bodyC, rimC, topLight * (.20 + .80 * prox));
  cc += rimC * edge * prox * 1.10;
  cc += vec3(.030, .055, .125) * (1. - ndl) * body * .50;

  float a = smoothstep(thr, thr + .035, height) * band * mask * gain;
  return vec4(cc, a);
}


void main(){
  vec2 uv = vUv;
  float aspect = uRes.x / max(uRes.y, 1.);
  vec2 p = vec2((uv.x - .5) * aspect, uv.y - .5);
  p += (uPointer - .5) * vec2(.032, .020);

  float sunX = clamp(.385 * aspect, .062, .420);
  vec2 sunPos = vec2(sunX + .016 * sin(uTime * .019), HORIZON + .030 + .007 * sin(uTime * .043));
  float dSun = length((p - sunPos) * vec2(1.0, 1.30));

  // ── sky above the horizon ───────────────────────────────
  float st = clamp((p.y - HORIZON) / .55, 0., 1.);
  vec3 col = mix(vec3(.46, .125, .050), vec3(.085, .042, .075), smoothstep(0., .028, st));
  col = mix(col, vec3(.022, .020, .062), smoothstep(.02, .085, st));
  col = mix(col, vec3(.0045, .0085, .0340), smoothstep(.08, .38, st));
  col = mix(col, vec3(.0012, .0020, .0090), smoothstep(.40, .90, st));
  col += vec3(.0016, .0042, .0120) * smoothstep(.05, .85, st) * (0.55 + 0.45 * (1. - uv.x));

  // stars
  {
    vec2 sp = vec2(p.x * aspect, p.y) * 170.;
    vec2 id = floor(sp), f = fract(sp) - .5;
    float h = hash21(id + 7.3);
    if (h > .987 && p.y > .08){
      float tw = .55 + .45 * sin(uTime * (1.1 + h * 2.2) + h * 33.);
      float m = smoothstep(.10, .0, length(f)) * tw;
      float mask = smoothstep(.08, .28, p.y) * (1. - smoothstep(.78, 1.0, p.y));
      col += mix(vec3(.42, .52, .82), vec3(.92, .82, .68), h) * m * .60 * mask;
    }
  }

  // sun disc + bloom
  float disc = smoothstep(.020, .009, dSun);
  float bloom = exp(-dSun * 12.0) * .75 + exp(-dSun * 3.6) * .17 + exp(-dSun * 1.3) * .022;
  col += vec3(1.20, .62, .30) * bloom * .62;
  col += vec3(2.40, 1.55, .95) * disc * 1.8;

  // ember band on the horizon
  float band = exp(-abs(p.y - HORIZON) * 17.0) * (.30 + .70 * exp(-abs(p.x - sunPos.x) * 1.8)) * (.55 + .45 * fbm(vec2(p.x * 2.6, 4.4), 3));
  col += vec3(1.0, .40, .17) * band * .17;

  // ── high cirrus ─────────────────────────────────────────
  {
    float c = cloudField(p, 1.25, 9.0, vec2(uTime * .0042, uTime * .0011), 3.1, 3, 1.2);
    c = c * .84 + fbm(vec2(p.x * 8., p.y * 30.) + uTime * .006, 2) * .16;
    float a = smoothstep(.60, .75, c) * smoothstep(.10, .34, p.y) * (1. - smoothstep(.56, .90, p.y));
    vec3 cc = mix(vec3(.16, .10, .15), vec3(.85, .45, .28), exp(-dSun * 2.4));
    col = mix(col, cc, a * .22);
  }

  // ── thin cloud veil crossing the sun ────────────────────
  {
    float v = cloudField(p, 2.2, 10.5, vec2(uTime * .012, uTime * .002), 9.3, 4, 1.7);
    float a = smoothstep(.555, .640, v) * smoothstep(HORIZON + .150, HORIZON + .030, p.y) * smoothstep(HORIZON - .02, HORIZON + .02, p.y);
    float prox = exp(-length((p - sunPos) * vec2(.9, 2.4)) * 1.9);
    vec3 cc = mix(vec3(.035, .022, .034), vec3(.55, .24, .14), prox);
    col = mix(col, cc, a * .55);
  }

  // ── cloud banks on the horizon (two layers, backlit) ───
  {
    vec4 back = cloudBand(p, sunPos, .62, .045, 7.0, .455, .95);
    col = mix(col, back.rgb * .60, back.a * .90);
    vec4 front = cloudBand(p, sunPos, 1.00, .000, 0.0, .470, 1.10);
    col = mix(col, front.rgb, front.a);
    col += vec3(1.0, .52, .24) * exp(-abs(p.y - HORIZON) * 30.) * front.a * .10;
  }

  // ── haze valley under the bank ──────────────────────────
  {
    float d = smoothstep(HORIZON + .004, HORIZON - .050, p.y);
    col = mix(col, vec3(.012, .013, .034), d * .94);
    // soft cloud tops far below
    float below = max(.002, HORIZON + .004 - p.y);
    vec2 w = vec2(p.x * (1.6 / (below + .10)), 1.7 / (below + .10)) + vec2(uTime * .010, 0.);
    float n = fbm(w * 1.4, 4);
    col = mix(col, vec3(.030, .022, .040), smoothstep(.42, .66, n) * smoothstep(0., .06, below) * .55);
  }

  // ── god rays ────────────────────────────────────────────
  {
    float ang = atan(p.y - sunPos.y, p.x - sunPos.x);
    float n1 = fbm(vec2(ang * 7.0, uTime * .028), 3);
    float n2 = fbm(vec2(ang * 18.0 - uTime * .016, 4.7), 2);
    float shafts = pow(clamp(n1 * .70 + n2 * .40, 0., 1.), 3.0);
    float reach = exp(-dSun * 1.10) * smoothstep(HORIZON - .02, HORIZON + .26, p.y) * (1. - smoothstep(.44, .84, p.y));
    col += vec3(1.0, .42, .17) * shafts * reach * .30;
  }

  // ── ridges (far ones break through the cloud sea) ───────
  {
    float h1 = -.320 + (fbm(vec2(p.x * 1.15 + 3.0, 7.7), 3) - .5) * .190 + .022 * sin(p.x * 3.1 + 1.2);
    float m1 = smoothstep(h1 + .0015, h1 - .0015, p.y);
    vec3 c1 = mix(vec3(.030, .018, .024), vec3(.012, .008, .014), smoothstep(-.28, -.18, p.y));
    c1 += vec3(.72, .24, .10) * exp(-abs(p.y - h1) * 95.) * .45;
    col = mix(col, c1, m1);

    float h2 = -.385 + (fbm(vec2(p.x * 2.05 + 12.0, 2.3), 4) - .5) * .200 + .016 * sin(p.x * 5.3 + 2.7);
    float m2 = smoothstep(h2 + .0015, h2 - .0015, p.y);
    vec3 c2 = mix(vec3(.014, .0095, .014), vec3(.0048, .0040, .0075), smoothstep(-.40, -.28, p.y));
    col = mix(col, c2, m2);

    float h3 = -.455 + (fbm(vec2(p.x * 3.3 + 21.0, 9.1), 3) - .5) * .160 + .012 * sin(p.x * 9.0 + 4.1);
    float m3 = smoothstep(h3 + .0015, h3 - .0015, p.y);
    col = mix(col, vec3(.0020, .0018, .0032), m3);
  }

  // ── motes ───────────────────────────────────────────────
  {
    vec2 mp = vec2(uv.x * aspect, uv.y);
    for (int i = 0; i < 2; i++){
      float fi = float(i);
      float sc = 13.0 + fi * 9.0;
      vec2 gp = mp * sc;
      gp.y += uTime * (.30 + fi * .16);
      gp.x += sin(uTime * .25 + fi) * .4;
      vec2 id = floor(gp);
      vec2 f = fract(gp) - .5;
      float h = hash21(id + fi * 13.7);
      if (h > .912){
        float tw = .55 + .45 * sin(uTime * 1.3 + h * 40.);
        float rad = .05 + .045 * hash21(id + 2.9);
        float m = smoothstep(rad, 0., length(f)) * tw;
        vec2 world = (id + .5) / sc;
        float warm = exp(-distance(world, vec2(sunPos.x * .5 + .5, sunPos.y + .5)) * 3.2);
        col += mix(vec3(.50, .58, .86), vec3(1.55, .98, .62), warm) * m * (.24 + .55 * warm) * (1. - fi * .25);
      }
    }
  }

  // ── grade ───────────────────────────────────────────────
  float vig = smoothstep(1.42, .38, length((uv - .5) * vec2(1.02, 1.10)));
  col *= mix(.64, 1.0, vig);
  col = aces(col * 1.02);
  col = pow(max(col, 0.), vec3(1. / 2.2));
  col += (hash21(uv * uRes + fract(uTime) * 137.) - .5) * .009;
  outColor = vec4(col, 1.);
}`;

export function startShader(canvas) {
  const gl = canvas.getContext('webgl2', {antialias: false, alpha: false, depth: false, powerPreference: 'high-performance'});
  if (!gl) { document.body.classList.add('no-webgl'); return null; }

  const compile = (type, src) => {
    const s = gl.createShader(type);
    gl.shaderSource(s, src); gl.compileShader(s);
    if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) {
      console.warn('shader:', gl.getShaderInfoLog(s)); return null;
    }
    return s;
  };
  const vs = compile(gl.VERTEX_SHADER, VERT);
  const fs = compile(gl.FRAGMENT_SHADER, FRAG);
  if (!vs || !fs) { document.body.classList.add('no-webgl'); return null; }

  const prog = gl.createProgram();
  gl.attachShader(prog, vs); gl.attachShader(prog, fs); gl.linkProgram(prog);
  if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) {
    console.warn('link:', gl.getProgramInfoLog(prog));
    document.body.classList.add('no-webgl'); return null;
  }
  gl.useProgram(prog);

  const buf = gl.createBuffer();
  gl.bindBuffer(gl.ARRAY_BUFFER, buf);
  gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW);
  const loc = gl.getAttribLocation(prog, 'aPos');
  gl.enableVertexAttribArray(loc);
  gl.vertexAttribPointer(loc, 2, gl.FLOAT, false, 0, 0);

  const uRes = gl.getUniformLocation(prog, 'uRes');
  const uTime = gl.getUniformLocation(prog, 'uTime');
  const uPointer = gl.getUniformLocation(prog, 'uPointer');

  const reduce = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  const fixedQuality = location.search.includes('hq');
  const mobile = matchMedia('(max-width: 980px)').matches;
  let scale = mobile ? .55 : .70;
  const maxDpr = 1.35;
  let raf = 0, last = 0, acc = 0, frames = 0, running = true;
  const pointer = {x: .5, y: .5, tx: .5, ty: .5};

  const resize = () => {
    const dpr = Math.min(window.devicePixelRatio || 1, maxDpr);
    const w = Math.max(1, Math.round(canvas.clientWidth * dpr * scale));
    const h = Math.max(1, Math.round(canvas.clientHeight * dpr * scale));
    if (canvas.width !== w || canvas.height !== h) {
      canvas.width = w; canvas.height = h;
      gl.viewport(0, 0, w, h);
    }
  };

  const draw = (now) => {
    if (!running) return;
    raf = requestAnimationFrame(draw);
    if (!last) last = now;
    const dt = now - last; last = now;

    acc += dt; frames++;
    if (acc > 1600) {
      const fps = frames * 1000 / acc;
      if (!fixedQuality && fps < 48 && scale > .34) { scale = Math.max(.34, scale - .07); resize(); }
      acc = 0; frames = 0;
    }

    pointer.x += (pointer.tx - pointer.x) * .05;
    pointer.y += (pointer.ty - pointer.y) * .05;

    gl.uniform2f(uRes, canvas.width, canvas.height);
    gl.uniform1f(uTime, reduce ? 26.0 : now * .001);
    gl.uniform2f(uPointer, pointer.x, pointer.y);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
  };

  const onMove = (e) => {
    const t = e.touches ? e.touches[0] : e;
    if (!t) return;
    pointer.tx = t.clientX / window.innerWidth;
    pointer.ty = 1 - t.clientY / window.innerHeight;
  };
  window.addEventListener('pointermove', onMove, {passive: true});
  window.addEventListener('resize', () => { resize(); }, {passive: true});
  document.addEventListener('visibilitychange', () => {
    running = !document.hidden;
    last = 0;
    if (running) raf = requestAnimationFrame(draw);
  });

  resize();
  raf = requestAnimationFrame(draw);
  return { stop() { running = false; cancelAnimationFrame(raf); } };
}
