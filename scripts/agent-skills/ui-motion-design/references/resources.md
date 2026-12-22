# Choosing a reference

Use the closest example to study one interaction. Check the current docs,
framework version, accessibility, license and bundle cost before using code.
Some catalogs include paid assets. Keep references out of the runtime unless
the implementation needs them.

## Interface patterns

| Need | Where to look | What to examine |
| --- | --- | --- |
| Agent activity | [AffectUI](https://affectui.com) · [source](https://github.com/flohoeller/affectui) | Separate tool calls, approvals and results |
| Dense dashboard | [BoardUI](https://boardui.com) | Hierarchy, responsive grouping and chart summaries |
| Chart interaction | [Evil Charts](https://evilcharts.com) | Labels, series changes and tooltip behavior |
| Control feedback | [Bencho](https://bencho.dev) | Adjust a live interaction and compare timings |
| Keyboard and RTL | [Kobra](https://kobra.systems) | Focus order and direction of movement |
| State transitions | [Transitions.dev](https://transitions.dev) | Entrance, exit and reversal |
| React blocks | [Arc UI](https://uiarc.dev) | Component composition and dependencies |
| Web and React Native | [beUI](https://beui.dev) | Platform-specific gesture conventions |
| Art direction | [HorizonX](https://horizonx.so) | Mockups and textures for an appropriate creative brief |
| Broader discovery | [Libraries.dev](https://libraries.dev) | Find candidates when local primitives leave a gap |

## Motion tools

| Output | Candidate and scope |
| --- | --- |
| Interactive UI | [Motion](https://github.com/motiondivision/motion) for layout, gestures and presence. [Anime.js](https://github.com/juliangarnier/anime) for sequenced DOM or SVG animation. |
| Changing numeric targets | [Ola](https://github.com/franciscop/ola) for continuously retargeted values. [Shifty](https://github.com/jeremyckahn/shifty) for interpolating custom values. [TweenJS](https://github.com/CreateJS/TweenJS) for existing CreateJS projects. |
| Authored artwork | [Lottie Web](https://github.com/airbnb/lottie-web) for compatible exported animations. Provide a static frame and stop playback offscreen. |
| Drawing and editing | [Konva](https://github.com/konvajs/konva) for canvas object selection and transforms. [Two.js](https://github.com/jonobr1/two.js) for vector scenes. [LUME](https://github.com/lume/lume) for 3D web scenes. |
| Rendered sequences | [Remotion skills](https://github.com/remotion-dev/skills) for React video workflows. [Motion Canvas](https://github.com/motion-canvas/motion-canvas) for scripted diagrams. [Manim](https://github.com/ManimCommunity/manim) for mathematical explanations. |
| GIF delivery | [gifenc](https://github.com/mattdesl/gifenc) to encode rendered frames. Check palette, transparency, loop seam and file size. |
