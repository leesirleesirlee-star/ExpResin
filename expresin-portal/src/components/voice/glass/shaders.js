/*
Adapted from zq52xy/glass-voice-orb-study (non-commercial study license).
Original shader passes derive from the siri27 study; see NOTICE.md.
*/

import vertex from './shaders/screen.vert.glsl?raw'
import background from './shaders/background.frag.glsl?raw'
import wave from './shaders/wave.frag.glsl?raw'
import dots from './shaders/dots.frag.glsl?raw'
import compose from './shaders/compose.frag.glsl?raw'
import glass from './shaders/glass.frag.glsl?raw'

export const GLASS_SHADERS = {
  vertex,
  fragments: { background, wave, dots, compose, glass },
}
