/*
Adapted from zq52xy/glass-voice-orb-study (non-commercial study license).
Original spring model: https://github.com/zq52xy/glass-voice-orb-study
Changes: dialog state is independent from voice state so the expanded glass
surface can stay open while the assistant is idle, listening, or speaking.
*/

const TAU = Math.PI * 2
const EPS = 1e-4
const MASS = 1

function springParams(response, dampingRatio) {
  const r = Math.max(response, EPS)
  const damp = Math.max(0, dampingRatio)
  const omega = TAU / r
  return {
    mass: MASS,
    stiffness: MASS * omega * omega,
    damping: 2 * damp * MASS * omega,
    naturalAngularFrequency: omega,
  }
}

function integrate(value, velocity, target, p, dt) {
  const omega0 = p.stiffness / p.mass
  const s = p.naturalAngularFrequency
  const r = p.damping / (2 * p.mass)
  const t = Math.max(dt, 0)
  const c = value - target
  if (t <= 0 || (c === 0 && velocity === 0)) return [value, velocity]
  let m
  let pv
  if (r < s) {
    const f = Math.sqrt(omega0 - r * r)
    const u = Math.exp(-r * t)
    const h = Math.cos(f * t)
    const d = Math.sin(f * t)
    const S = (velocity + r * c) / f
    const E = c * h + S * d
    m = u * E
    pv = u * (-r * E + (-c * f * d + S * f * h))
  } else if (s < r) {
    const f = Math.sqrt(r * r - omega0)
    const u = -r + f
    const h = -r - f
    const d = (velocity - h * c) / (u - h)
    const e = c - d
    const S = Math.exp(u * t)
    const E = Math.exp(h * t)
    m = d * S + e * E
    pv = d * u * S + e * h * E
  } else {
    const f = Math.exp(-r * t)
    const u = velocity + r * c
    const h = c + u * t
    m = f * h
    pv = f * (u - r * h)
  }
  return [target + m, pv]
}

class Spring {
  constructor(value, response, dampingRatio) {
    this.value = value
    this.velocity = 0
    this.target = value
    this.params = springParams(response, dampingRatio)
  }

  setOptions(response, dampingRatio) {
    this.params = springParams(response, dampingRatio)
  }

  setTarget(target) {
    this.target = target
  }

  step(dt) {
    const next = integrate(this.value, this.velocity, this.target, this.params, dt)
    this.value = next[0]
    this.velocity = next[1]
    return this.value
  }
}

const OPEN = { response: 0.314, dampingRatio: 1 }
const CLOSE = { response: 0.3, dampingRatio: 1 }
const STATES = {
  idle: { waveActive: true, fluidDots: false },
  listening: { waveActive: true, fluidDots: false },
  speaking: { waveActive: true, fluidDots: false },
  thinking: { waveActive: false, fluidDots: true },
}
const DIALOG_OPEN = { response: 0.52, dampingRatio: 0.66 }
const DIALOG_CLOSE = { response: 0.38, dampingRatio: 0.82 }
const WAVE_PHASE_WRAP = 62.831848
const WAVE_SPEED_BASE = -2.5
const WAVE_SPEED_AUDIO = -12
const AUDIO_DRIVE_SCALE = 0.4

function audioDrive(bands) {
  if (!bands) return 0
  const peak = Math.max(bands.low || 0, bands.mid || 0, bands.high || 0)
  return Math.max(0, Math.min(1, peak * AUDIO_DRIVE_SCALE))
}

export class GlassVoiceState {
  constructor() {
    this.mode = 'idle'
    this.dialogOpen = false
    this.waveOpacity = new Spring(1, OPEN.response, OPEN.dampingRatio)
    this.fluidDots = new Spring(-1, 0.5, 0.85)
    this.effectScale = new Spring(1, 0.5, 1)
    this.press = new Spring(0, 0.2, 1)
    this.dialog = new Spring(0, DIALOG_OPEN.response, DIALOG_OPEN.dampingRatio)
    this.derived = {
      waveOpacity: 1,
      waveLayerOpacity: 0.98,
      wavePhase: 0,
      dotsResolved: -1,
      effectScale: 1,
      sharedResolved: 1,
      dotsAppear: 0,
      press: 0,
      dialog: 0,
    }
  }

  syncTargets() {
    const cfg = STATES[this.mode] || STATES.idle
    const waveActive = cfg.waveActive && !this.dialogOpen
    const dotsActive = cfg.fluidDots && !this.dialogOpen
    this.waveOpacity.setOptions(waveActive ? OPEN.response : CLOSE.response, OPEN.dampingRatio)
    this.waveOpacity.setTarget(waveActive ? 1 : 0)
    this.fluidDots.setTarget(dotsActive ? 1 : -1)
    this.effectScale.setTarget(dotsActive ? 2 / 3 : 1)
  }

  select(mode) {
    if (!STATES[mode]) return
    this.mode = mode
    this.syncTargets()
  }

  setDialog(open) {
    this.dialogOpen = Boolean(open)
    const cfg = open ? DIALOG_OPEN : DIALOG_CLOSE
    this.dialog.setOptions(cfg.response, cfg.dampingRatio)
    this.dialog.setTarget(open ? 1 : 0)
    this.syncTargets()
  }

  setPressed(pressed) {
    this.press.setTarget(pressed ? 1 : 0)
  }

  step(dt, bands) {
    const wave = this.waveOpacity.step(dt)
    const dots = this.fluidDots.step(dt)
    const scale = this.effectScale.step(dt)
    const press = this.press.step(dt)
    const dialog = this.dialog.step(dt)
    const d = this.derived
    d.waveOpacity = wave
    d.waveLayerOpacity = 0.98 * Math.min(1, Math.max(0, wave))
    d.dotsResolved = dots
    d.effectScale = scale
    d.wavePhase = (d.wavePhase + (WAVE_SPEED_BASE + WAVE_SPEED_AUDIO * audioDrive(bands)) * dt) % WAVE_PHASE_WRAP
    if (d.wavePhase < 0) d.wavePhase += WAVE_PHASE_WRAP
    d.sharedResolved = 1
    d.dotsAppear = Math.max(0, Math.min(1, dots))
    d.press = press
    d.dialog = dialog
    return d
  }
}
