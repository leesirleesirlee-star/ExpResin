<script setup>
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'

const props = defineProps({
  state: { type: String, default: 'idle' },
  reducedMotion: { type: Boolean, default: false },
})

const canvasRef = ref(null)
const fallback = ref(false)
const STATE_CODE = { idle: 0, listening: 1, thinking: 2, speaking: 3 }

let gl = null
let program = null
let raf = 0
let resizeObserver = null
let startedAt = performance.now()
let targetInput = 0
let targetOutput = 0
let smoothInput = 0
let smoothOutput = 0
let smoothState = 0
let lastFrame = startedAt
let uniforms = null
let disposed = false

const vertSrc = `
attribute vec2 a_pos;
void main() {
  gl_Position = vec4(a_pos, 0.0, 1.0);
}`

const fragSrc = `
precision highp float;

uniform vec2 u_res;
uniform float u_time;
uniform float u_input;
uniform float u_output;
uniform float u_state;
uniform float u_motion;

const float PI = 3.14159265;
const float TAU = 6.28318530;

float hash21(vec2 p) {
  p = fract(p * vec2(123.34, 456.21));
  p += dot(p, p + 45.32);
  return fract(p.x * p.y);
}

float noise(vec2 p) {
  vec2 i = floor(p);
  vec2 f = fract(p);
  f = f * f * (3.0 - 2.0 * f);
  float a = hash21(i);
  float b = hash21(i + vec2(1.0, 0.0));
  float c = hash21(i + vec2(0.0, 1.0));
  float d = hash21(i + vec2(1.0, 1.0));
  return mix(mix(a, b, f.x), mix(c, d, f.x), f.y);
}

float fbm(vec2 p) {
  float v = 0.0;
  float a = 0.5;
  mat2 r = mat2(0.80, 0.60, -0.60, 0.80);
  for (int i = 0; i < 3; i++) {
    v += a * noise(p);
    p = r * p * 2.02 + 9.7;
    a *= 0.5;
  }
  return v;
}

vec3 spectrum(float t) {
  float x = fract(t);
  vec3 c = mix(vec3(1.00, 0.40, 0.75), vec3(0.32, 0.92, 1.00), smoothstep(0.00, 0.34, x));
  c = mix(c, vec3(0.98, 0.95, 1.00), smoothstep(0.28, 0.56, x));
  c = mix(c, vec3(1.00, 0.67, 0.38), smoothstep(0.54, 0.80, x));
  c = mix(c, vec3(0.50, 0.45, 1.00), smoothstep(0.78, 1.00, x));
  return c;
}

void main() {
  vec2 uv = (gl_FragCoord.xy * 2.0 - u_res) / min(u_res.x, u_res.y);
  float t = u_time * mix(0.20, 1.0, u_motion);
  float inputLevel = clamp(u_input, 0.0, 1.0);
  float outputLevel = clamp(u_output, 0.0, 1.0);
  float speaking = smoothstep(2.15, 3.20, u_state);
  float thinking = smoothstep(1.15, 2.15, u_state) * (1.0 - speaking);
  float listening = smoothstep(0.15, 1.15, u_state) * (1.0 - speaking);
  float energy = 0.08 + inputLevel * 0.46 * listening + outputLevel * 0.78 * speaking + thinking * 0.05;

  float radius = 0.795;
  vec3 rayOrigin = vec3(0.0, 0.0, 2.65);
  vec3 rayDir = normalize(vec3(uv, -2.30));
  float b = dot(rayOrigin, rayDir);
  float c = dot(rayOrigin, rayOrigin) - radius * radius;
  float hit = b * b - c;

  float r = length(uv);
  float angle = atan(uv.y, uv.x);
  float outside = max(r - radius, 0.0);
  float halo = exp(-outside * 15.0);
  float ring = exp(-pow((outside - 0.007) * 145.0, 2.0));
  vec3 haloColor = spectrum(angle / TAU + t * 0.018) * (halo * 0.055 + ring * 0.18);
  float haloAlpha = clamp(halo * 0.16 + ring * 0.30, 0.0, 0.62);

  vec3 color = haloColor;
  float alpha = haloAlpha;

  if (hit > 0.0) {
    float distanceToSurface = -b - sqrt(hit);
    vec3 position = rayOrigin + distanceToSurface * rayDir;
    vec3 normal = normalize(position);
    vec3 view = normalize(position - rayOrigin);
    float ndv = clamp(dot(-view, normal), 0.0, 1.0);
    float fresnel = pow(1.0 - ndv, 3.0);
    float depth = clamp(normal.z, 0.0, 1.0);

    vec2 p = position.xy / radius;
    float pRadius = clamp(length(p), 0.0, 1.0);

    // 深色玻璃体：中心近黑，上下有极轻的紫灰透光。
    vec3 glass = mix(vec3(0.008, 0.007, 0.014), vec3(0.058, 0.044, 0.078),
                     smoothstep(-0.85, 0.90, normal.y) * 0.62);
    glass += vec3(0.012, 0.022, 0.046) * pow(1.0 - depth, 2.0) * 0.42;

    float haze = fbm(p * 1.35 + vec2(t * 0.025, -t * 0.018));
    glass += mix(vec3(0.020, 0.026, 0.060), vec3(0.095, 0.030, 0.090), haze)
      * 0.10 * (0.45 + 0.55 * depth);

    // 一条贯穿球体的主声波，带上下色散、白色波峰和柔和包络。
    float envelope = pow(max(0.0, cos(1.57079633 * min(abs(p.x) * 0.92, 1.0))), 2.0);
    float phase = p.x * 2.90 + 2.15 + t * 0.52;
    float waveY = envelope * (0.205 + energy * 0.048) * sin(phase);
    waveY += envelope * (0.014 + energy * 0.008) * sin(p.x * 7.2 - t * 0.72 + haze * 2.0);
    float d = p.y - waveY;
    float thickness = 0.105 * envelope + 0.020;
    float band = smoothstep(thickness, 0.0, abs(d));
    float core = exp(-pow(d / (0.017 + 0.006 * envelope), 2.0));
    float bleed = exp(-pow(d / (0.195 * envelope + 0.045), 2.0));
    float below = smoothstep(0.0, -thickness, d);
    float above = smoothstep(0.0, thickness, d);

    vec3 waveColor = mix(vec3(1.00, 0.96, 0.98), vec3(1.00, 0.38, 0.73), above);
    waveColor = mix(waveColor, vec3(0.30, 0.87, 1.00), below * 0.82);
    waveColor = mix(waveColor, vec3(1.00, 0.62, 0.31), below * above * 0.72);
    waveColor += vec3(1.00, 0.34, 0.74) * exp(-pow((d - thickness * 0.72) / 0.034, 2.0)) * 0.32;
    waveColor += vec3(0.34, 0.94, 1.00) * exp(-pow((d + thickness * 0.68) / 0.040, 2.0)) * 0.25;

    glass += waveColor * (band * 0.82 + core * 1.05 + bleed * 0.15) * (0.82 + energy * 0.30);
    glass += mix(vec3(0.18, 0.52, 1.00), vec3(1.00, 0.42, 0.74), 0.46)
      * exp(-length(p * vec2(0.92, 2.75)) * 3.2) * 0.045;

    // 玻璃边缘：粉、青、暖白三段折射光，不画虚线圆环。
    float rim = pow(1.0 - depth, 3.25);
    vec3 rimColor = mix(vec3(1.00, 0.36, 0.70), vec3(0.36, 0.91, 1.00),
                        0.5 + 0.5 * sin(angle + 1.25 + t * 0.03));
    rimColor = mix(rimColor, vec3(1.00, 0.82, 0.67),
                   0.32 + 0.32 * cos(angle * 2.0 - 0.5));
    glass += rimColor * rim * 0.82;
    glass += vec3(1.00, 0.98, 1.00) * pow(rim, 5.0) * 0.20;

    // 左上柔光反射 + 一枚紧致高光。
    float sheen = smoothstep(0.62, 0.04,
      length((p - vec2(-0.40, 0.38)) * vec2(0.60, 1.18)));
    glass += vec3(0.78, 0.83, 1.00) * sheen * 0.14 * (0.55 + 0.45 * depth);

    vec3 light = normalize(vec3(-0.54, 0.56, 0.64));
    vec3 halfway = normalize(light - view);
    float specular = pow(max(dot(normal, halfway), 0.0), 78.0);
    glass += vec3(1.00, 0.99, 0.96) * specular * 0.95;

    float lowerArc = exp(-pow(length((p - vec2(0.05, -0.66)) * vec2(1.55, 3.30)), 2.0));
    glass += vec3(0.95, 0.58, 0.38) * lowerArc * 0.12;

    if (thinking > 0.001) {
      glass += spectrum(angle / TAU + t * 0.08) * rim * thinking * 0.16;
    }

    glass *= mix(0.88, 1.02, smoothstep(-0.78, 0.72, normal.y));
    float peak = max(max(glass.r, glass.g), glass.b);
    glass = glass / (1.0 + peak * 0.10);

    color = glass + haloColor * 0.10;
    alpha = 1.0;
  }

  color = clamp(color, 0.0, 1.0);
  gl_FragColor = vec4(color * alpha, alpha);
}`

function compileShader(type, source) {
  const shader = gl.createShader(type)
  gl.shaderSource(shader, source)
  gl.compileShader(shader)
  if (!gl.getShaderParameter(shader, gl.COMPILE_STATUS)) {
    const message = gl.getShaderInfoLog(shader)
    gl.deleteShader(shader)
    throw new Error(message || 'shader compile failed')
  }
  return shader
}

function resize() {
  const canvas = canvasRef.value
  if (!canvas || !gl) return
  const width = Math.max(1, Math.round(canvas.clientWidth * Math.min(devicePixelRatio || 1, 1.75)))
  const height = Math.max(1, Math.round(canvas.clientHeight * Math.min(devicePixelRatio || 1, 1.75)))
  if (canvas.width !== width || canvas.height !== height) {
    canvas.width = width
    canvas.height = height
    gl.viewport(0, 0, width, height)
    if (uniforms) gl.uniform2f(uniforms.res, width, height)
  }
}

function render(now) {
  if (disposed || !gl || !program) return
  raf = requestAnimationFrame(render)
  const dt = Math.min(0.05, Math.max(0, (now - lastFrame) / 1000))
  lastFrame = now

  smoothInput += (targetInput - smoothInput) * (1 - Math.exp(-dt * 9))
  smoothOutput += (targetOutput - smoothOutput) * (1 - Math.exp(-dt * 9))
  const targetState = STATE_CODE[props.state] ?? 0
  smoothState += (targetState - smoothState) * (1 - Math.exp(-dt * 5))

  gl.useProgram(program)
  gl.uniform1f(uniforms.time, (now - startedAt) / 1000)
  gl.uniform1f(uniforms.input, smoothInput)
  gl.uniform1f(uniforms.output, smoothOutput)
  gl.uniform1f(uniforms.state, smoothState)
  gl.uniform1f(uniforms.motion, props.reducedMotion ? 0.16 : 1)
  gl.drawArrays(gl.TRIANGLES, 0, 3)
}

function init() {
  const canvas = canvasRef.value
  if (!canvas) return
  try {
    gl = canvas.getContext('webgl', {
      alpha: true,
      antialias: false,
      depth: false,
      premultipliedAlpha: true,
      powerPreference: 'high-performance',
    })
    if (!gl) throw new Error('WebGL unavailable')

    const vs = compileShader(gl.VERTEX_SHADER, vertSrc)
    const fs = compileShader(gl.FRAGMENT_SHADER, fragSrc)
    program = gl.createProgram()
    gl.attachShader(program, vs)
    gl.attachShader(program, fs)
    gl.linkProgram(program)
    if (!gl.getProgramParameter(program, gl.LINK_STATUS)) {
      throw new Error(gl.getProgramInfoLog(program) || 'program link failed')
    }
    gl.deleteShader(vs)
    gl.deleteShader(fs)
    gl.useProgram(program)
    gl.disable(gl.DEPTH_TEST)
    gl.enable(gl.BLEND)
    gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA)
    gl.clearColor(0, 0, 0, 0)

    const buffer = gl.createBuffer()
    gl.bindBuffer(gl.ARRAY_BUFFER, buffer)
    gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW)
    const pos = gl.getAttribLocation(program, 'a_pos')
    gl.enableVertexAttribArray(pos)
    gl.vertexAttribPointer(pos, 2, gl.FLOAT, false, 0, 0)

    uniforms = {
      res: gl.getUniformLocation(program, 'u_res'),
      time: gl.getUniformLocation(program, 'u_time'),
      input: gl.getUniformLocation(program, 'u_input'),
      output: gl.getUniformLocation(program, 'u_output'),
      state: gl.getUniformLocation(program, 'u_state'),
      motion: gl.getUniformLocation(program, 'u_motion'),
    }
    resize()
    resizeObserver = new ResizeObserver(resize)
    resizeObserver.observe(canvas)
    raf = requestAnimationFrame(render)
  } catch (error) {
    console.warn('[VoiceOrb] WebGL fallback:', error)
    fallback.value = true
    if (gl) {
      try {
        gl.getExtension('WEBGL_lose_context')?.loseContext()
      } catch {
        /* ignore */
      }
      gl = null
    }
  }
}

function setLevels(inputLevel = 0, outputLevel = 0) {
  targetInput = Math.max(0, Math.min(1, Number(inputLevel) || 0))
  targetOutput = Math.max(0, Math.min(1, Number(outputLevel) || 0))
}

defineExpose({ setLevels })

watch(
  () => props.state,
  (state) => {
    if (state === 'listening') {
      targetInput = Math.max(targetInput, 0.08)
    }
  },
)

onMounted(init)
onBeforeUnmount(() => {
  disposed = true
  cancelAnimationFrame(raf)
  resizeObserver?.disconnect()
  if (gl) gl.getExtension('WEBGL_lose_context')?.loseContext()
})
</script>

<template>
  <div class="orb" :class="[`orb--${state}`, { 'orb--fallback': fallback }]" aria-hidden="true">
    <div class="orb__aura"></div>
    <div class="orb__floor"></div>
    <canvas ref="canvasRef" class="orb__canvas"></canvas>
    <div class="orb__fallback"></div>
  </div>
</template>

<style scoped>
.orb {
  position: relative;
  width: min(61vh, 620px);
  aspect-ratio: 1;
  isolation: isolate;
  filter: saturate(1.03);
}

.orb__canvas,
.orb__fallback,
.orb__aura,
.orb__floor {
  position: absolute;
  border-radius: 50%;
}

.orb__canvas {
  inset: 0;
  z-index: 2;
  width: 100%;
  height: 100%;
  animation: orb-breathe 7s ease-in-out infinite;
}

.orb__aura {
  inset: -12%;
  z-index: 0;
  opacity: 0.3;
  background: conic-gradient(
    from 215deg,
    rgba(66, 224, 255, 0.18),
    rgba(87, 104, 255, 0.17),
    rgba(218, 82, 255, 0.16),
    rgba(255, 185, 104, 0.12),
    rgba(76, 237, 205, 0.14),
    rgba(66, 224, 255, 0.18)
  );
  filter: blur(58px);
  transform: scale(0.97);
  animation: aura-drift 10s ease-in-out infinite;
}

.orb__floor {
  left: 19%;
  right: 19%;
  bottom: -5%;
  z-index: 1;
  height: 10%;
  border-radius: 50%;
  background:
    radial-gradient(ellipse at center, rgba(103, 155, 255, 0.22), transparent 58%),
    radial-gradient(ellipse at 65% 40%, rgba(255, 176, 95, 0.14), transparent 66%);
  filter: blur(20px);
  opacity: 0.65;
}

.orb__fallback {
  display: none;
  inset: 4%;
  z-index: 2;
  overflow: hidden;
  background:
    radial-gradient(circle at 33% 28%, rgba(255, 255, 255, 0.88) 0 1.5%, transparent 9%),
    radial-gradient(ellipse at 50% 51%, rgba(255, 255, 255, 0.84) 0 4%, rgba(255, 120, 205, 0.34) 11%, rgba(90, 210, 255, 0.24) 18%, transparent 30%),
    radial-gradient(circle at 50% 52%, #0a0811 40%, #151020 65%, #08070c 76%);
  box-shadow:
    inset 0 0 34px rgba(255, 121, 208, 0.18),
    inset 0 0 18px rgba(96, 224, 255, 0.18),
    inset -16px -20px 48px rgba(92, 52, 168, 0.30),
    0 0 58px rgba(105, 103, 255, 0.16);
}

.orb__fallback::before {
  content: '';
  position: absolute;
  inset: 0;
  border-radius: 50%;
  background: conic-gradient(
    from 220deg,
    #ff59c7,
    #6ae8ff 22%,
    #fff4f9 38%,
    #7a60ff 58%,
    #ffb97a 78%,
    #ff59c7
  );
  opacity: 0.62;
  filter: blur(3px);
  mask: radial-gradient(circle, transparent 58%, #000 65%, #000 71%, transparent 73%);
}

.orb__fallback::after {
  content: '';
  position: absolute;
  left: 18%;
  top: 13%;
  width: 40%;
  height: 24%;
  border-radius: 50%;
  background: radial-gradient(ellipse, rgba(255, 255, 255, 0.58), transparent 68%);
  filter: blur(6px);
  transform: rotate(-18deg);
}

.orb--fallback .orb__canvas {
  display: none;
}
.orb--fallback .orb__fallback {
  display: block;
}

.orb--listening .orb__aura {
  opacity: 0.46;
  animation-duration: 7s;
}

.orb--thinking .orb__aura {
  opacity: 0.5;
  filter: blur(52px) hue-rotate(20deg);
  animation-duration: 5.4s;
}

.orb--speaking .orb__aura {
  opacity: 0.56;
  animation-duration: 6s;
}

@keyframes aura-drift {
  0%,
  100% {
    transform: scale(0.96) rotate(-2deg);
    opacity: 0.26;
  }
  50% {
    transform: scale(1.03) rotate(2deg);
    opacity: 0.42;
  }
}

@keyframes orb-breathe {
  0%,
  100% {
    transform: scale(0.995);
  }
  50% {
    transform: scale(1.004);
  }
}

@media (max-width: 900px) {
  .orb {
    width: min(78vw, 490px);
  }
}

@media (prefers-reduced-motion: reduce) {
  .orb__canvas,
  .orb__aura,
  .orb__fallback {
    animation: none;
  }
}
</style>
