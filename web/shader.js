/* Shader backdrop — volumetric sunset, drifting cloud sea, light shafts and motes.
   WebGL2, single full-screen pass, adaptive resolution to hold ~60fps on a phone. */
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

float hash21(vec2 p){ p = fract(p * vec2(123.34, 456.21)); p += dot(p, p + 45.32); return fract(p.x * p.y); }

float vnoise(vec2 p){
  vec2 i = floor(p), f = fract(p);
  vec2 u = f * f * (3. - 2. * f);
  float a = hash21(i), b = hash21(i + vec2(1., 0.)), c = hash21(i + vec2(0., 1.)), d = hash21(i + vec2(1., 1.));
  return mix(mix(a, b, u.x), mix(c, d, u.x), u.y);
}

float fbm(vec2 p, int oct){
  float v = 0., a = .5;
  mat2 rot = mat2(.8, .6, -.6, .8);
  for (int i = 0; i < 8; i++){
    if (i >= oct) break;
    v += a * vnoise(p);
    p = rot * p * 2.03 + 11.7;
    a *= .5;
  }
  return v;
}

/* Domain-warped cloud field, stretched along the horizon like a cloud sea. */
float cloudField(vec2 uv, int oct){
  vec2 p = vec2(uv.x * 1.9, uv.y * 3.4) + vec2(uTime * .006, uTime * .0016);
  vec2 q = vec2(fbm(p, 3), fbm(p + vec2(5.2, 1.3), 3));
  vec2 r = vec2(fbm(p + 4. * q + vec2(1.7, 9.2) + uTime * .012, oct),
                fbm(p + 4. * q + vec2(8.3, 2.8) + uTime * .009, oct));
  return fbm(p + 3.6 * r, oct + 1);
}

void main(){
  vec2 uv = vUv;
  vec2 cc = uv - .5;
  float aspect = uRes.x / max(uRes.y, 1.);
  vec2 p = vec2(cc.x * aspect, cc.y);

  // slow pointer parallax
  vec2 par = (uPointer - .5) * .035;
  p += par;

  float horizon = .02;
  float above = smoothstep(-.55, .55, p.y);
  float sunY = -.015 + .012 * sin(uTime * .07);

  // ── sky ────────────────────────────────────────────────
  vec3 zenith  = vec3(.010, .013, .028);
  vec3 high    = vec3(.060, .045, .090);
  vec3 mid     = vec3(.34, .150, .195);
  vec3 low     = vec3(1.06, .55, .30);
  vec3 ground  = vec3(.16, .105, .12);

  float t = clamp((p.y + .44) / .98, 0., 1.);
  vec3 sky = mix(low, mid, smoothstep(.02, .46, t));
  sky = mix(sky, high, smoothstep(.42, .80, t));
  sky = mix(sky, zenith, smoothstep(.74, 1.05, t));
  sky *= 1.02;                       // exposure

  // sun disc + hazy bloom
  vec2 sunPos = vec2(-.10 + .05 * sin(uTime * .03), sunY);
  float dSun = length((p - sunPos) * vec2(1., 1.12));
  float disc = smoothstep(.026, .008, dSun);
  float halo = exp(-dSun * 4.2) * .95 + exp(-dSun * 1.15) * .34;
  sky += vec3(1.0, .58, .28) * halo * .62;
  sky += vec3(1.85, 1.34, .95) * disc;

  // ── clouds ─────────────────────────────────────────────
  float lift = smoothstep(-.06, .62, p.y);
  float density = 0.;
  float light = 0.;

  if (p.y > -.18){
    // Cheap density for the light-ray march.
    float coarse = cloudField(uv + vec2(0., .02), 2);
    vec2 sunDir = normalize(sunPos - p);
    float occ = 0., steps = 14.;
    for (float i = 1.; i <= 14.; i++){
      vec2 sp = p + sunDir * (i / steps) * 1.05;
      float d = cloudField(vec2(sp.x / aspect + .5, sp.y * .5 + .5) + vec2(0., .02), 2);
      occ += smoothstep(.52, .86, d) * (1. - i / steps);
    }
    float rays = exp(-occ * 2.6);
    sky += vec3(1.0, .64, .34) * rays * .55 * exp(-dSun * 1.15);

    density = cloudField(uv, 4);
    float edge = smoothstep(.60, .86, density);
    float core = smoothstep(.70, .95, density);

    // lighting: near the sun = warm rim, away = cool shadowed underside
    float sunProx = exp(-distance(uv * vec2(1., 1.25), sunPos * vec2(1., 1.25)) * 2.1);
    vec3 cloudShade = mix(vec3(.055, .050, .085), vec3(.24, .15, .21), sunProx);
    vec3 cloudLit   = mix(vec3(.62, .40, .38), vec3(1.85, 1.20, .78), sunProx);
    light = sunProx;
    vec3 cloudCol = mix(cloudShade, cloudLit, smoothstep(.42, .96, density) * (.40 + .60 * sunProx)) * 1.15;
    cloudCol += vec3(1.0, .72, .5) * core * sunProx * .55;

    // far cloud bank sits lower and fades into haze
    float fade = smoothstep(-.16, .30, p.y) * (1. - smoothstep(.55, .92, p.y) * .55);
    sky = mix(sky, cloudCol, edge * fade * .96);
    sky += vec3(1.0, .80, .60) * core * fade * .05;
  }

  // sun pillar: the glow smeared straight down onto the haze
  float pillar = exp(-abs(p.x - sunPos.x) * 9.0) * exp(-max(0., sunY - p.y) * 3.2) * .55;
  sky += vec3(1.0, .62, .34) * pillar * smoothstep(-.10, .45, p.y);

  // ── light shafts from the sun ───────────────────────────
  {
    float ang = atan(p.y - sunY, p.x - sunPos.x);
    float n1 = vnoise(vec2(ang * 9.0, uTime * .035));
    float n2 = vnoise(vec2(ang * 21.0 - uTime * .02, 3.7));
    float shafts = pow(clamp(n1 * .65 + n2 * .45, 0., 1.), 3.2);
    float reach = exp(-dSun * .85) * smoothstep(-.55, .35, p.y);
    sky += vec3(1.0, .66, .36) * shafts * reach * .55;
  }

  // ── horizon ridge (dark pine silhouettes) ──────────────
  float ridgeH = -.40 + .045 * sin(p.x * 2.1 + .8) + .028 * sin(p.x * 5.7 + 2.1)
               + .016 * sin(p.x * 11. + 4.2) + .010 * sin(p.x * 23. + 1.1);
  float ridge = smoothstep(ridgeH + .004, ridgeH - .004, p.y);
  // distant haze line
  float haze = exp(-abs(p.y + .40) * 18.) * .35;
  sky += vec3(1.0, .66, .45) * haze;

  vec3 ridgeCol = mix(vec3(.045, .032, .045), vec3(.12, .075, .09), smoothstep(-.75, -.30, p.y));
  sky = mix(sky, ridgeCol, ridge * .92);

  // far treeline fringe
  float fringe = smoothstep(ridgeH + .03, ridgeH, p.y) - ridge;
  sky += vec3(.9, .55, .4) * max(fringe, 0.) * .10;

  // ── floating motes ─────────────────────────────────────
  vec2 mp = vec2(uv.x * aspect, uv.y);
  for (int i = 0; i < 3; i++){
    float fi = float(i);
    vec2 gp = mp * (14. + fi * 8.);
    gp.y += uTime * (.35 + fi * .18);
    vec2 id = floor(gp);
    vec2 f = fract(gp) - .5;
    float h = hash21(id + fi * 7.7);
    float h2 = hash21(id + 3.1 + fi);
    if (h > .90){
      float tw = .5 + .5 * sin(uTime * 1.7 + h2 * 24.);
      float rad = .055 + .035 * h2;
      float m = smoothstep(rad, 0., length(f)) * tw;
      vec2 world = (id + .5 + vec2(sin(uTime * .4 + h2 * 9.) * .18, 0.)) / (14. + fi * 8.);
      float warm = exp(-distance(world, vec2(sunPos.x * .5 + .5, sunY + .45)) * 3.);
      sky += mix(vec3(.75, .78, .95), vec3(1.6, 1.2, .8), warm) * m * (.30 + .5 * warm) * (1. - fi * .22);
    }
  }

  // ── grade ──────────────────────────────────────────────
  float vig = smoothstep(1.32, .30, length(cc * vec2(1.02, 1.12)));
  sky *= mix(.82, 1.0, vig);

  // gentle film grain
  float g = hash21(uv * uRes + fract(uTime) * 137.) - .5;
  sky += g * .012;

  // warm/cool split-tone + ACES-ish tonemap
  sky = mix(sky, sky * vec3(1.05, .98, .93), smoothstep(.5, 1., t));
  sky = (sky * (2.51 * sky + .03)) / (sky * (2.43 * sky + .59) + .14);
  sky = pow(max(sky, 0.), vec3(.4545));
  sky = mix(sky, sky * vec3(1.02, 1.0, .99), .6);

  outColor = vec4(sky, 1.);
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
  const mobile = matchMedia('(max-width: 860px)').matches;
  let scale = mobile ? .5 : .62;      // internal render scale
  let maxDpr = 1.4;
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

    // adaptive quality: if we can't hold ~50fps, render smaller
    acc += dt; frames++;
    if (acc > 1400) {
      const fps = frames * 1000 / acc;
      if (fps < 46 && scale > .32) { scale = Math.max(.32, scale - .08); resize(); }
      acc = 0; frames = 0;
    }

    pointer.x += (pointer.tx - pointer.x) * .045;
    pointer.y += (pointer.ty - pointer.y) * .045;

    gl.uniform2f(uRes, canvas.width, canvas.height);
    gl.uniform1f(uTime, reduce ? 12.0 : now * .001);
    gl.uniform2f(uPointer, pointer.x, pointer.y);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
  };

  const onMove = (e) => {
    const t = e.touches ? e.touches[0] : e;
    pointer.tx = (t.clientX / window.innerWidth);
    pointer.ty = 1 - (t.clientY / window.innerHeight);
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
  return {
    stop() { running = false; cancelAnimationFrame(raf); },
  };
}
