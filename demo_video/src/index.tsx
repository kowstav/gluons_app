import React from "react";
import { Composition, registerRoot } from "remotion";
import "./site.css";
import { Film } from "./film";
import { DURATION, FPS } from "./time";
registerRoot(() => <Composition id="Gluons" component={Film} durationInFrames={DURATION} fps={FPS} width={1920} height={1080} defaultProps={{ music: true, blur: true }} />);
