/*
Adapted from zq52xy/glass-voice-orb-study (non-commercial study license).
Changes: configurable display-surface size and a taller dark container for
ExpResin's transcript/chart layout.
*/

export function buildUniforms(renderer, layout, options = {}) {
  const channels = renderer.channels
  const dpr = renderer.dpr
  const num = (key, fallback) =>
    typeof options[key] === 'number' ? options[key] : fallback
  const res = [renderer.width, renderer.height]
  const canvas = [renderer.width, renderer.height]
  const effectRes = layout.effectSize
  const anchor = [0.5, 0.5]
  const mouse = [0, 0, 0, 0]
  const audio = channels.audio || { low: 0, mid: 0, high: 0 }

  const wave = {
    uResolution: effectRes,
    uTime: renderer.time,
    uMouse: mouse,
    uResolved: channels.sharedResolved,
    uLayerOpacity: channels.waveLayerOpacity,
    uUnresolvedScale: 0.14,
    uEffectScale: channels.effectScale,
    uAnchor: anchor,
    uAmplitude: num('waveAmplitude', 0.22),
    uFreq: 1.1,
    uAberrationFreq: 1,
    uWavePhase: channels.wavePhase,
    uWaveSpeed: -1,
    uWaveScale: num('waveScale', 0.9),
    uAberration: num('waveAberration', 2.6),
    uThickness: num('waveThickness', 3),
    uIntensity: num('waveIntensity', 2),
    uFalloff: 1.7,
    uEdgeMask: 0.4,
    uEdgeMaskInset: 0,
    uBandFill: num('waveBandFill', 30000),
    uBandFillThickness: num('waveBandFillThickness', 0.08),
    uSoftness: num('waveSoftness', 2.5),
    uLow: audio.low,
    uMid: audio.mid,
    uHigh: audio.high,
    uLowAmplitude: 6,
    uLowIntensity: 1.5,
    uMidAberration: 0.8,
    uMidAberrationAmplitude: 0.05,
    uMidBandFill: 0,
    uMidSoftness: 0.4,
    uHighAberration: 0.5,
    uHighAberrationAmplitude: 0.06,
    uWhiteClip: num('waveWhiteClip', 1),
  }

  const dots = {
    uResolution: effectRes,
    uTime: renderer.time,
    uMouse: mouse,
    uDotsResolved: channels.dotsResolved,
    uEffectScale: channels.effectScale,
    uAnchor: anchor,
    uRotation: 0.7,
    uRingRadius: 0.45,
    uDotRadius: 0.1,
    uPairOffset: 0.085,
    uPairSmoothness: 0.2,
    uSmoothness: 0.2,
    uProgress0: 0,
    uProgress1: 0,
    uProgress2: 0,
    uProgress3: 0,
    uProgress4: 0,
    uProgress5: 0,
    uScaleDuration: 2,
    uScaleStagger: 0.167,
    uScaleMin: 0.001,
    uScaleMax: 0.65,
    uGlowIntensity: num('dotGlow', 0.04),
    uFalloffPower: 0.7,
    uGlowFadeStart: 0,
    uGlowFadeEnd: 0.7,
    uDotsAberration: -0.05,
    uCenterCore: 0.5,
    uDotsScale: 1,
    uAppear: channels.dotsAppear,
  }

  const background = {
    uResolution: res,
    uTextureSize: [renderer.background.width, renderer.background.height],
    uCanvasSize: canvas,
    uBackgroundReady: renderer.background.ready,
  }

  const compose = {
    uResolution: res,
    uCanvasSize: canvas,
    uEffectOrigin: layout.effectOrigin,
    uEffectSize: layout.effectSize,
    uContainerStrength:
      num('containerStrength', 0.92) * Math.min(1, Math.max(0, channels.sharedResolved)),
    uContainerBlack: num('containerBlack', 0.34),
    uContainerFade: num('containerFade', 1.24),
    uContainerGauss: num('containerGauss', 4.6),
  }

  const glass = {
    uResolution: res,
    uTextureSize: [renderer.background.width, renderer.background.height],
    uPanelSize: layout.panelSize,
    uCanvasSize: canvas,
    uPanelOrigin: layout.panelOrigin,
    uMarginPx: layout.margin,
    uCornerRadius: layout.cornerRadius,
    uHeight: num('glassHeight', 20) * dpr,
    uCurvature: num('curvature', 1),
    uRefractAmount: num('refractAmount', -68) * dpr,
    uAngle: 0,
    uGradRadialMix: 0.08,
    uKeyAngle: Math.PI * 0.25,
    uFillAngle: Math.PI * 1.25,
    uHlHeight: num('hlHeight', 2.5) * dpr,
    uHlCut: num('hlCut', 0.52),
    uHlNorm: 8,
    // 高光带随展开进度收敛：球体状态保留玻璃边缘质感，
    // 全屏对话时不再沿屏幕四边画出一圈亮边（视觉上的“边框”）。
    uHlAmount: num('hlAmount', 0.82) * (1 - Math.max(0, Math.min(1, layout.progress || 0))),
    uHlCurv: 1,
    // 保持背景干净：不渲染球体外部投影和底部焦散反光。
    uShadowAmount: 0,
    uCausticAmount: 0,
    uShadowOffsetY: num('shadowOffsetY', 0.3),
    uCausticOffsetY: num('causticOffsetY', -1),
    uProjectionSoftness: num('projectionSoftness', 4.2) * dpr,
    uBackgroundReady: renderer.background.ready,
  }

  return { background, wave, dots, compose, glass }
}
