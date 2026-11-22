/*
Adapted from zq52xy/glass-voice-orb-study (non-commercial study license).
Original: https://github.com/zq52xy/glass-voice-orb-study
Changes: larger dialog surface, responsive layout for an embedded Vue stage,
and an original procedural backdrop instead of the study's restricted photos.
*/

import { applyTextures, applyUniforms, createProgram, createTarget, disposeTarget } from './glassPipeline.js'
import { GLASS_SHADERS } from './shaders.js'
import { buildUniforms } from './glassUniforms.js'

const DPR_CAP = 1.75
const CORNER_MAX = 44
const clamp = (value, min, max) => Math.max(min, Math.min(max, value))

function makeBackdropTexture(gl, color = '#f7f5f0') {
  const width = 2
  const height = 2
  const canvas = document.createElement('canvas')
  canvas.width = width
  canvas.height = height
  const ctx = canvas.getContext('2d')
  ctx.fillStyle = color
  ctx.fillRect(0, 0, width, height)

  const texture = gl.createTexture()
  gl.bindTexture(gl.TEXTURE_2D, texture)
  gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, false)
  gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA8, gl.RGBA, gl.UNSIGNED_BYTE, canvas)
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR)
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR)
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE)
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE)
  return { texture, width, height, ready: 1 }
}

export class GlassOrbRenderer {
  constructor(canvas, options = {}) {
    this.canvas = canvas
    this.options = {
      ballWidth: 220,
      dialogWidth: 860,
      dialogHeight: 540,
      margin: 20,
      cornerMax: CORNER_MAX,
      centerOffsetY: 0,
      ...options,
    }
    this.gl = canvas.getContext('webgl2', {
      antialias: false,
      alpha: false,
      depth: false,
      preserveDrawingBuffer: false,
    })
    if (!this.gl) throw new Error('WebGL2 is not available')
    this.passes = {}
    this.effectTarget = null
    this.sceneTarget = null
    this.background = { texture: null, width: 1, height: 1, ready: 0 }
    this.dpr = 1
    this.width = 1
    this.height = 1
    this.time = 0
    this.channels = null
    this.vao = null
    this.disposed = false
  }

  async init() {
    const gl = this.gl
    const { vertex, fragments } = GLASS_SHADERS
    for (const name in fragments) {
      this.passes[name] = createProgram(gl, vertex, fragments[name])
    }
    this.vao = gl.createVertexArray()
    this.background = makeBackdropTexture(gl, '#f7f5f0')
    this.backgroundColor = '#f7f5f0'
    this.resize()
  }

  setBackground(color) {
    if (!this.gl || this.disposed || this.backgroundColor === color) return
    const next = makeBackdropTexture(this.gl, color)
    if (this.background?.texture) this.gl.deleteTexture(this.background.texture)
    this.background = next
    this.backgroundColor = color
  }

  resize() {
    if (!this.gl || this.disposed) return
    this.dpr = Math.min(window.devicePixelRatio || 1, DPR_CAP)
    const width = Math.max(1, Math.floor(this.canvas.clientWidth * this.dpr))
    const height = Math.max(1, Math.floor(this.canvas.clientHeight * this.dpr))
    if (this.canvas.width !== width || this.canvas.height !== height) {
      this.canvas.width = width
      this.canvas.height = height
    }
    this.width = width
    this.height = height
    this.gl.viewport(0, 0, width, height)
    this._ensureTargets(this._layout())
  }

  _layout() {
    const press = this.channels ? this.channels.press : 0
    const rawDialog = this.channels ? this.channels.dialog || 0 : 0
    const closeBounce = 0.032
    const dialog =
      rawDialog < 0
        ? (-closeBounce * Math.tanh(-rawDialog / closeBounce))
        : Math.min(1.08, rawDialog)
    const open = Math.max(0, Math.min(1, dialog))
    const breathe = Math.sin(this.time * 1.65) * 0.028 * (1 - open)
    const scale = 1 + press * 0.018 + breathe
    const dpr = this.dpr
    const margin = this.options.margin * dpr
    const viewportW = this.width / dpr
    const viewportH = this.height / dpr
    const fullscreen = this.options.fullscreen === true
    const maxInnerW = Math.max(240, viewportW - (fullscreen ? 0 : 48) - this.options.margin * 2)
    const maxInnerH = Math.max(220, viewportH - (fullscreen ? 0 : 48) - this.options.margin * 2)
    const baseWidth = Math.min(this.options.ballWidth, maxInnerW)
    const base = baseWidth * dpr * scale
    const dw = clamp(fullscreen ? maxInnerW : this.options.dialogWidth, 280, maxInnerW) * dpr
    const dh = clamp(fullscreen ? maxInnerH : this.options.dialogHeight, 260, maxInnerH) * dpr
    const innerW = base + (dw - base) * dialog
    const innerH = base + (dh - base) * dialog
    const panelW = innerW + margin * 2
    const panelH = innerH + margin * 2
    const effectW = Math.max(1, Math.round(innerW * 1.18))
    const effectH = Math.max(1, Math.round(innerH * 1.18))
    const half = Math.min(innerW, innerH) * 0.5
    const corner = Math.min(half, half + (this.options.cornerMax * dpr - half) * open)
    const cx = (this.width - panelW) * 0.5
    const cy = (this.height - panelH) * 0.5 - (this.options.centerOffsetY || 0) * dpr
    const panelCenterY = cy + panelH * 0.5
    return {
      margin,
      cornerRadius: corner,
      panelOrigin: [cx, cy],
      panelSize: [panelW, panelH],
      effectOrigin: [(this.width - effectW) * 0.5, panelCenterY - effectH * 0.5],
      effectSize: [effectW, effectH],
      innerSize: [innerW, innerH],
      progress: open,
    }
  }

  _ensureTargets(layout) {
    const gl = this.gl
    const [ew, eh] = layout.effectSize
    if (!this.effectTarget || this.effectTarget.width !== ew || this.effectTarget.height !== eh) {
      disposeTarget(gl, this.effectTarget)
      this.effectTarget = createTarget(gl, ew, eh)
    }
    if (!this.sceneTarget || this.sceneTarget.width !== this.width || this.sceneTarget.height !== this.height) {
      disposeTarget(gl, this.sceneTarget)
      this.sceneTarget = createTarget(gl, this.width, this.height)
    }
  }

  setFrame(channels, time) {
    this.channels = channels
    this.time = time
  }

  _draw(pass, uniforms, textures) {
    const gl = this.gl
    gl.useProgram(pass.program)
    gl.bindVertexArray(this.vao)
    applyUniforms(gl, pass, uniforms)
    applyTextures(gl, pass, textures)
    gl.drawArrays(gl.TRIANGLES, 0, 3)
  }

  _premultBlend(on) {
    const gl = this.gl
    if (!on) {
      gl.disable(gl.BLEND)
      return
    }
    gl.enable(gl.BLEND)
    gl.blendEquation(gl.FUNC_ADD)
    gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA)
  }

  render() {
    if (!this.channels || this.disposed) return
    const gl = this.gl
    const layout = this._layout()
    this._ensureTargets(layout)
    const uniforms = buildUniforms(this, layout, this.options)
    const bg = this.background.texture

    gl.bindFramebuffer(gl.FRAMEBUFFER, this.effectTarget.framebuffer)
    gl.viewport(0, 0, this.effectTarget.width, this.effectTarget.height)
    this._premultBlend(false)
    gl.clearColor(0, 0, 0, 0)
    gl.clear(gl.COLOR_BUFFER_BIT)
    this._premultBlend(true)
    if (this.channels.waveLayerOpacity > 0.001) this._draw(this.passes.wave, uniforms.wave)
    if (this.channels.dotsAppear > 0.001) this._draw(this.passes.dots, uniforms.dots)

    this._premultBlend(false)
    gl.bindFramebuffer(gl.FRAMEBUFFER, this.sceneTarget.framebuffer)
    gl.viewport(0, 0, this.width, this.height)
    gl.clearColor(0, 0, 0, 1)
    gl.clear(gl.COLOR_BUFFER_BIT)
    this._draw(this.passes.background, uniforms.background, [{ name: 'uBackground', texture: bg }])
    this._premultBlend(true)
    this._draw(this.passes.compose, uniforms.compose, [{ name: 'uEffectTexture', texture: this.effectTarget.texture }])

    this._premultBlend(false)
    gl.bindFramebuffer(gl.FRAMEBUFFER, null)
    gl.viewport(0, 0, this.width, this.height)
    this._draw(this.passes.glass, uniforms.glass, [
      { name: 'uSceneTexture', texture: this.sceneTarget.texture },
      { name: 'uBackground', texture: bg },
    ])
  }

  contentRectCss() {
    const layout = this._layout()
    const d = this.dpr
    return {
      x: (layout.panelOrigin[0] + layout.margin) / d,
      y: (layout.panelOrigin[1] + layout.margin) / d,
      width: layout.innerSize[0] / d,
      height: layout.innerSize[1] / d,
      progress: layout.progress,
    }
  }

  destroy() {
    if (this.disposed) return
    this.disposed = true
    const gl = this.gl
    if (!gl) return
    disposeTarget(gl, this.effectTarget)
    disposeTarget(gl, this.sceneTarget)
    if (this.background.texture) gl.deleteTexture(this.background.texture)
    for (const key in this.passes) gl.deleteProgram(this.passes[key].program)
    if (this.vao) gl.deleteVertexArray(this.vao)
    gl.getExtension('WEBGL_lose_context')?.loseContext()
    this.gl = null
  }
}
