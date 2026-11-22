/*
Adapted from zq52xy/glass-voice-orb-study (non-commercial study license).
Original: https://github.com/zq52xy/glass-voice-orb-study
Changes: ES module form for the ExpResin non-commercial voice lab.
See LICENSE.txt and NOTICE.md in this directory.
*/

function createShader(gl, type, source) {
  const shader = gl.createShader(type)
  gl.shaderSource(shader, source)
  gl.compileShader(shader)
  if (!gl.getShaderParameter(shader, gl.COMPILE_STATUS)) {
    const log = gl.getShaderInfoLog(shader) || 'shader compile error'
    gl.deleteShader(shader)
    throw new Error(log)
  }
  return shader
}

export function createProgram(gl, vertexSource, fragmentSource) {
  const vertex = createShader(gl, gl.VERTEX_SHADER, vertexSource)
  const fragment = createShader(gl, gl.FRAGMENT_SHADER, fragmentSource)
  const program = gl.createProgram()
  gl.attachShader(program, vertex)
  gl.attachShader(program, fragment)
  gl.linkProgram(program)
  gl.deleteShader(vertex)
  gl.deleteShader(fragment)
  if (!gl.getProgramParameter(program, gl.LINK_STATUS)) {
    const log = gl.getProgramInfoLog(program) || 'program link error'
    gl.deleteProgram(program)
    throw new Error(log)
  }
  return { program, uniforms: new Map() }
}

function uniformLocation(gl, pass, name) {
  if (!pass.uniforms.has(name)) {
    pass.uniforms.set(name, gl.getUniformLocation(pass.program, name))
  }
  return pass.uniforms.get(name)
}

export function createTarget(gl, width, height) {
  const texture = gl.createTexture()
  gl.bindTexture(gl.TEXTURE_2D, texture)
  gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA8, width, height, 0, gl.RGBA, gl.UNSIGNED_BYTE, null)
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR)
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR)
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE)
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE)
  const framebuffer = gl.createFramebuffer()
  gl.bindFramebuffer(gl.FRAMEBUFFER, framebuffer)
  gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, texture, 0)
  gl.bindFramebuffer(gl.FRAMEBUFFER, null)
  return { framebuffer, texture, width, height }
}

export function disposeTarget(gl, target) {
  if (!target) return
  gl.deleteFramebuffer(target.framebuffer)
  gl.deleteTexture(target.texture)
}

export function applyUniforms(gl, pass, values) {
  for (const name in values) {
    const loc = uniformLocation(gl, pass, name)
    if (loc === null) continue
    const value = values[name]
    if (typeof value === 'number') {
      gl.uniform1f(loc, value)
    } else if (value.length === 2) {
      gl.uniform2f(loc, value[0], value[1])
    } else if (value.length === 4) {
      gl.uniform4f(loc, value[0], value[1], value[2], value[3])
    } else if (value.length === 3) {
      gl.uniform3f(loc, value[0], value[1], value[2])
    }
  }
}

export function applyTextures(gl, pass, textures) {
  if (!textures) return
  textures.forEach((entry, unit) => {
    gl.activeTexture(gl.TEXTURE0 + unit)
    gl.bindTexture(gl.TEXTURE_2D, entry.texture)
    const loc = uniformLocation(gl, pass, entry.name)
    if (loc !== null) gl.uniform1i(loc, unit)
  })
}
