import { useEffect, useRef } from 'react';
import * as THREE from 'three';

export type HologramState = 'idle' | 'listening' | 'thinking' | 'speaking';

export interface HologramCoreProps {
  state?: HologramState;
  palette?: 'amber' | 'blue';
  audioLevel?: number; // 0.0 to 1.0
  frequencyData?: number[]; // Array of normalized frequency values
  className?: string;
  onClick?: () => void;
}

const SPIKE_COUNT = 96;
const PARTICLE_COUNT = 1600;

const CORE_VERTEX_SHADER = /* glsl */ `
  uniform float uTime;
  uniform float uWaveAmp;

  varying vec3 vNormal;
  varying vec3 vViewDir;

  void main() {
    float w1 = sin(position.x * 2.4 + uTime * 1.1) * cos(position.y * 2.4 - uTime * 0.85);
    float w2 = sin(position.z * 2.1 + uTime * 0.9) * cos(position.x * 1.9 + uTime * 0.7);
    float displacement = clamp((w1 * 0.55 + w2 * 0.45) * uWaveAmp, -0.04, 0.04);

    vec3 displaced = position + normal * displacement;
    vec4 mvPos = modelViewMatrix * vec4(displaced, 1.0);
    vNormal = normalize(normalMatrix * normal);
    vViewDir = normalize(-mvPos.xyz);

    gl_Position = projectionMatrix * mvPos;
  }
`;

const CORE_FRAGMENT_SHADER = /* glsl */ `
  uniform float uGlow;
  uniform vec3 uDeepColor;
  uniform vec3 uMidColor;
  uniform vec3 uBrightColor;

  varying vec3 vNormal;
  varying vec3 vViewDir;

  void main() {
    vec3 N = normalize(vNormal);
    vec3 V = normalize(vViewDir);
    float ndotv = max(dot(N, V), 0.0);
    float fresnel = pow(1.0 - ndotv, 2.1);

    vec3 body = mix(uDeepColor, uMidColor, pow(ndotv, 1.4) * 0.65);
    vec3 color = mix(body, uBrightColor, clamp(fresnel * uGlow, 0.0, 1.0));
    float alpha = clamp(0.45 + fresnel * 0.52, 0.0, 0.96);

    gl_FragColor = vec4(color, alpha);
  }
`;

function createCoreGlowTexture(isBlue: boolean): THREE.Texture {
  const canvas = document.createElement('canvas');
  canvas.width = 64;
  canvas.height = 64;
  const ctx = canvas.getContext('2d');
  if (ctx) {
    const gradient = ctx.createRadialGradient(32, 32, 0, 32, 32, 32);
    gradient.addColorStop(0, 'rgba(255, 255, 255, 1)');
    if (isBlue) {
      gradient.addColorStop(0.25, 'rgba(56, 189, 248, 0.9)');
      gradient.addColorStop(0.6, 'rgba(37, 99, 235, 0.28)');
      gradient.addColorStop(1, 'rgba(37, 99, 235, 0)');
    } else {
      gradient.addColorStop(0.25, 'rgba(255, 209, 102, 0.88)');
      gradient.addColorStop(0.6, 'rgba(255, 157, 28, 0.25)');
      gradient.addColorStop(1, 'rgba(255, 157, 28, 0)');
    }
    ctx.fillStyle = gradient;
    ctx.fillRect(0, 0, 64, 64);
  }
  return new THREE.CanvasTexture(canvas);
}

function createCircleRingGeometry(radius: number, segments = 128): THREE.BufferGeometry {
  const points: THREE.Vector3[] = [];
  for (let i = 0; i <= segments; i++) {
    const theta = (i / segments) * Math.PI * 2;
    points.push(new THREE.Vector3(Math.cos(theta) * radius, Math.sin(theta) * radius, 0));
  }
  return new THREE.BufferGeometry().setFromPoints(points);
}

function createSegmentedArcGeometry(
  radius: number,
  segments = 48,
  gapFraction = 0.35,
): THREE.BufferGeometry {
  const points: THREE.Vector3[] = [];
  const step = (Math.PI * 2) / segments;
  for (let i = 0; i < segments; i++) {
    const start = i * step;
    const end = start + step * (1 - gapFraction);
    const sub = 3;
    for (let j = 0; j < sub; j++) {
      const a0 = start + ((end - start) * j) / sub;
      const a1 = start + ((end - start) * (j + 1)) / sub;
      points.push(new THREE.Vector3(Math.cos(a0) * radius, Math.sin(a0) * radius, 0));
      points.push(new THREE.Vector3(Math.cos(a1) * radius, Math.sin(a1) * radius, 0));
    }
  }
  return new THREE.BufferGeometry().setFromPoints(points);
}

function createFramingTicksGeometry(innerR: number, outerR: number): THREE.BufferGeometry {
  const points: THREE.Vector3[] = [];
  const angles = [0, Math.PI / 4, Math.PI / 2, (3 * Math.PI) / 4, Math.PI, (5 * Math.PI) / 4, (3 * Math.PI) / 2, (7 * Math.PI) / 4];
  for (let i = 0; i < angles.length; i++) {
    const a = angles[i];
    const rOut = i % 2 === 0 ? outerR : innerR + (outerR - innerR) * 0.55;
    points.push(new THREE.Vector3(Math.cos(a) * innerR, Math.sin(a) * innerR, 0));
    points.push(new THREE.Vector3(Math.cos(a) * rOut, Math.sin(a) * rOut, 0));
  }
  return new THREE.BufferGeometry().setFromPoints(points);
}

export function HologramCore({
  state = 'idle',
  palette = 'amber',
  audioLevel = 0,
  frequencyData = [],
  className = '',
  onClick,
}: HologramCoreProps) {
  const containerRef = useRef<HTMLDivElement>(null);
  const stateRef = useRef<HologramState>(state);
  const audioLevelRef = useRef<number>(audioLevel);
  const frequencyDataRef = useRef<number[]>(frequencyData);
  const isBlue = palette === 'blue';

  stateRef.current = state;
  audioLevelRef.current = audioLevel;
  frequencyDataRef.current = frequencyData;

  useEffect(() => {
    const container = containerRef.current;
    if (!container) return;

    const width = container.clientWidth || 400;
    const height = container.clientHeight || 400;

    const scene = new THREE.Scene();
    const camera = new THREE.PerspectiveCamera(44, width / height, 0.1, 100);
    camera.position.z = 5.1;

    const renderer = new THREE.WebGLRenderer({
      alpha: false,
      antialias: true,
      powerPreference: 'high-performance',
    });
    renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
    renderer.setSize(width, height);
    renderer.setClearColor(isBlue ? 0x05070d : 0x000000, 1);
    container.appendChild(renderer.domElement);

    const rootGroup = new THREE.Group();
    scene.add(rootGroup);

    const COLOR_ORANGE = new THREE.Color(isBlue ? 0x2563eb : 0xff9d1c);
    const COLOR_AMBER = new THREE.Color(isBlue ? 0x3b82f6 : 0xffb84d);
    const COLOR_GOLD = new THREE.Color(isBlue ? 0x38bdf8 : 0xffd166);
    const DEEP_TONE = isBlue ? new THREE.Vector3(0.02, 0.08, 0.24) : new THREE.Vector3(0.18, 0.07, 0.01);
    const MID_TONE = isBlue ? new THREE.Vector3(0.145, 0.388, 0.922) : new THREE.Vector3(1.0, 0.616, 0.11);
    const BRIGHT_TONE = isBlue ? new THREE.Vector3(0.22, 0.741, 0.973) : new THREE.Vector3(1.0, 0.82, 0.40);

    // ── a) Dense glowing particle-filament core ──────────────────────
    const coreUniforms = {
      uTime: { value: 0 },
      uWaveAmp: { value: 0.015 },
      uGlow: { value: 1.15 },
      uDeepColor: { value: DEEP_TONE },
      uMidColor: { value: MID_TONE },
      uBrightColor: { value: BRIGHT_TONE },
    };
    const innerSphereGeo = new THREE.SphereGeometry(0.66, 64, 64);
    const innerSphereMat = new THREE.ShaderMaterial({
      uniforms: coreUniforms,
      vertexShader: CORE_VERTEX_SHADER,
      fragmentShader: CORE_FRAGMENT_SHADER,
      transparent: true,
      blending: THREE.AdditiveBlending,
      depthWrite: false,
    });
    const innerSphere = new THREE.Mesh(innerSphereGeo, innerSphereMat);
    rootGroup.add(innerSphere);

    // Particle filament cloud arranged in layered spherical shells
    const particlePositions = new Float32Array(PARTICLE_COUNT * 3);
    const particleBase = new Float32Array(PARTICLE_COUNT * 3);
    const particleColors = new Float32Array(PARTICLE_COUNT * 3);
    const particlePhases = new Float32Array(PARTICLE_COUNT);

    const goldenAngle = Math.PI * (3 - Math.sqrt(5));
    for (let i = 0; i < PARTICLE_COUNT; i++) {
      const t = i / PARTICLE_COUNT;
      const yUnit = 1 - t * 2;
      const rSlice = Math.sqrt(Math.max(0, 1 - yUnit * yUnit));
      const theta = goldenAngle * i + Math.sin(t * 24.0) * 0.25;
      const shell = 0.68 + ((i % 7) / 6) * 0.36;

      const x = Math.cos(theta) * rSlice * shell;
      const y = yUnit * shell;
      const z = Math.sin(theta) * rSlice * shell;

      particlePositions[i * 3] = x;
      particlePositions[i * 3 + 1] = y;
      particlePositions[i * 3 + 2] = z;
      particleBase[i * 3] = x;
      particleBase[i * 3 + 1] = y;
      particleBase[i * 3 + 2] = z;
      particlePhases[i] = t * Math.PI * 8;

      const c = new THREE.Color().lerpColors(
        COLOR_ORANGE,
        i % 3 === 0 ? COLOR_GOLD : COLOR_AMBER,
        (i % 10) / 10,
      );
      particleColors[i * 3] = c.r;
      particleColors[i * 3 + 1] = c.g;
      particleColors[i * 3 + 2] = c.b;
    }

    const particleGeo = new THREE.BufferGeometry();
    particleGeo.setAttribute('position', new THREE.BufferAttribute(particlePositions, 3));
    particleGeo.setAttribute('color', new THREE.BufferAttribute(particleColors, 3));

    const glowTexture = createCoreGlowTexture(isBlue);
    const particleMat = new THREE.PointsMaterial({
      size: 0.044,
      map: glowTexture,
      vertexColors: true,
      transparent: true,
      opacity: 0.85,
      blending: THREE.AdditiveBlending,
      depthWrite: false,
    });
    const coreParticles = new THREE.Points(particleGeo, particleMat);
    rootGroup.add(coreParticles);

    // Subtle curved filament rings inside the core
    const filamentGroup = new THREE.Group();
    rootGroup.add(filamentGroup);
    const filamentMat = new THREE.LineBasicMaterial({
      color: COLOR_AMBER,
      transparent: true,
      opacity: 0.26,
      blending: THREE.AdditiveBlending,
    });
    const filament1Geo = createCircleRingGeometry(0.92, 96);
    const filament1 = new THREE.Line(filament1Geo, filamentMat);
    filament1.rotation.x = Math.PI / 3;
    filamentGroup.add(filament1);

    const filament2Geo = createCircleRingGeometry(0.98, 96);
    const filament2 = new THREE.Line(filament2Geo, filamentMat);
    filament2.rotation.y = Math.PI / 3;
    filament2.rotation.x = -Math.PI / 5;
    filamentGroup.add(filament2);

    // ── b) Concentric segmented golden HUD rings & framing lines ─────────────
    const hudGroup = new THREE.Group();
    rootGroup.add(hudGroup);

    const innerHudGeo = createCircleRingGeometry(1.22, 128);
    const innerHudMat = new THREE.LineBasicMaterial({
      color: COLOR_AMBER,
      transparent: true,
      opacity: 0.42,
      blending: THREE.AdditiveBlending,
    });
    const innerHudRing = new THREE.Line(innerHudGeo, innerHudMat);
    hudGroup.add(innerHudRing);

    const segRingGeo = createSegmentedArcGeometry(1.36, 48, 0.38);
    const segRingMat = new THREE.LineBasicMaterial({
      color: COLOR_ORANGE,
      transparent: true,
      opacity: 0.52,
      blending: THREE.AdditiveBlending,
    });
    const segRing = new THREE.LineSegments(segRingGeo, segRingMat);
    hudGroup.add(segRing);

    const perimeterGeo = createCircleRingGeometry(1.50, 128);
    const perimeterMat = new THREE.LineBasicMaterial({
      color: COLOR_GOLD,
      transparent: true,
      opacity: 0.34,
      blending: THREE.AdditiveBlending,
    });
    const perimeterRing = new THREE.Line(perimeterGeo, perimeterMat);
    hudGroup.add(perimeterRing);

    const outerFrameGeo = createSegmentedArcGeometry(1.88, 32, 0.48);
    const outerFrameMat = new THREE.LineBasicMaterial({
      color: COLOR_AMBER,
      transparent: true,
      opacity: 0.24,
      blending: THREE.AdditiveBlending,
    });
    const outerFrameRing = new THREE.LineSegments(outerFrameGeo, outerFrameMat);
    hudGroup.add(outerFrameRing);

    const ticksGeo = createFramingTicksGeometry(1.91, 2.08);
    const ticksMat = new THREE.LineBasicMaterial({
      color: COLOR_GOLD,
      transparent: true,
      opacity: 0.25,
      blending: THREE.AdditiveBlending,
    });
    const ticksMesh = new THREE.LineSegments(ticksGeo, ticksMat);
    hudGroup.add(ticksMesh);

    // ── c) 96 smooth radial equalizer spikes around the perimeter ring ───────
    const spikeGeo = new THREE.BoxGeometry(0.015, 1.0, 0.015);
    spikeGeo.translate(0, 0.5, 0); // Scale along +Y grows radially outward from perimeter
    const spikeMat = new THREE.MeshBasicMaterial({
      color: 0xffffff,
      transparent: true,
      opacity: 0.88,
      blending: THREE.AdditiveBlending,
      depthWrite: false,
    });
    const spikeMesh = new THREE.InstancedMesh(spikeGeo, spikeMat, SPIKE_COUNT);
    const dummy = new THREE.Object3D();
    const spikeHeights = new Float32Array(SPIKE_COUNT).fill(0.05);
    const spikeBaseRadius = 1.51;

    for (let i = 0; i < SPIKE_COUNT; i++) {
      const c = new THREE.Color().lerpColors(
        COLOR_ORANGE,
        COLOR_GOLD,
        0.5 + 0.5 * Math.sin((i / SPIKE_COUNT) * Math.PI * 4),
      );
      spikeMesh.setColorAt(i, c);
    }
    if (spikeMesh.instanceColor) spikeMesh.instanceColor.needsUpdate = true;
    hudGroup.add(spikeMesh);

    // Gentle pointer parallax
    let targetTiltX = 0;
    let targetTiltY = 0;
    let currentTiltX = 0;
    let currentTiltY = 0;

    const handlePointerMove = (e: PointerEvent) => {
      const rect = container.getBoundingClientRect();
      const nx = ((e.clientX - rect.left) / rect.width) * 2 - 1;
      const ny = -(((e.clientY - rect.top) / rect.height) * 2 - 1);
      targetTiltX = ny * 0.14;
      targetTiltY = nx * 0.18;
    };

    const handlePointerLeave = () => {
      targetTiltX = 0;
      targetTiltY = 0;
    };

    container.addEventListener('pointermove', handlePointerMove);
    container.addEventListener('pointerleave', handlePointerLeave);

    const resizeObserver = new ResizeObserver((entries) => {
      for (const entry of entries) {
        const nw = entry.contentRect.width;
        const nh = entry.contentRect.height;
        if (nw > 0 && nh > 0) {
          camera.aspect = nw / nh;
          camera.updateProjectionMatrix();
          renderer.setSize(nw, nh);
        }
      }
    });
    resizeObserver.observe(container);

    // Smooth animation state with heavy lerp damping (0.06–0.08)
    let animationFrameId: number;
    let time = 0;
    let smoothAudio = 0;
    let smoothScale = 1.0;
    let smoothWaveAmp = 0.014;
    let smoothGlow = 1.15;
    let smoothParticleOpacity = 0.85;
    let smoothParticleSize = 0.044;

    const animate = () => {
      animationFrameId = requestAnimationFrame(animate);

      const currentState = stateRef.current;
      const rawAudio = Math.min(1.0, Math.max(0.0, audioLevelRef.current || 0));
      const freqs = frequencyDataRef.current;

      smoothAudio += (rawAudio - smoothAudio) * 0.07;
      time += 0.016;

      // Calm pointer tilt + steady breathing float
      currentTiltX += (targetTiltX - currentTiltX) * 0.06;
      currentTiltY += (targetTiltY - currentTiltY) * 0.06;
      rootGroup.rotation.x = currentTiltX;
      rootGroup.rotation.y = currentTiltY;
      rootGroup.position.y = Math.sin(time * 1.1) * 0.03;

      // State targets (clamped wave amplitudes, calm rotations)
      let targetScale = 1.0 + Math.sin(time * 1.35) * 0.025;
      let targetWaveAmp = 0.012;
      let targetGlow = 1.1;
      let targetParticleOpacity = 0.82;
      let targetParticleSize = 0.043;
      let coreRotSpeed = 0.0028;
      let segRotSpeed = 0.0032;

      if (currentState === 'listening') {
        const clampedAudio = Math.min(0.65, smoothAudio);
        targetScale = 1.03 + clampedAudio * 0.16 + Math.sin(time * 1.6) * 0.02;
        targetWaveAmp = Math.min(0.036, 0.016 + clampedAudio * 0.03);
        targetGlow = 1.28 + clampedAudio * 0.45;
        targetParticleOpacity = 0.92;
        targetParticleSize = 0.046 + clampedAudio * 0.014;
        coreRotSpeed = 0.0042;
        segRotSpeed = 0.0055;
      } else if (currentState === 'thinking') {
        targetScale = 1.01 + Math.sin(time * 2.0) * 0.032;
        targetWaveAmp = 0.024;
        targetGlow = 1.2 + Math.sin(time * 2.2) * 0.16;
        targetParticleOpacity = 0.88;
        targetParticleSize = 0.046;
        coreRotSpeed = 0.0068;
        segRotSpeed = 0.0085;
      } else if (currentState === 'speaking') {
        const clampedAudio = Math.min(0.75, smoothAudio);
        targetScale = 1.02 + clampedAudio * 0.15 + Math.sin(time * 1.8) * 0.018;
        targetWaveAmp = Math.min(0.038, 0.018 + clampedAudio * 0.03);
        targetGlow = 1.25 + clampedAudio * 0.42;
        targetParticleOpacity = 0.9;
        targetParticleSize = 0.045 + clampedAudio * 0.014;
        coreRotSpeed = 0.0048;
        segRotSpeed = 0.006;
      }

      // Heavy lerp damping (0.06-0.08)
      smoothScale += (targetScale - smoothScale) * 0.07;
      smoothWaveAmp += (targetWaveAmp - smoothWaveAmp) * 0.07;
      smoothGlow += (targetGlow - smoothGlow) * 0.07;
      smoothParticleOpacity += (targetParticleOpacity - smoothParticleOpacity) * 0.07;
      smoothParticleSize += (targetParticleSize - smoothParticleSize) * 0.07;

      coreUniforms.uTime.value = time;
      coreUniforms.uWaveAmp.value = smoothWaveAmp;
      coreUniforms.uGlow.value = smoothGlow;

      innerSphere.scale.set(smoothScale, smoothScale, smoothScale);
      innerSphere.rotation.y += coreRotSpeed;

      filamentGroup.rotation.y -= coreRotSpeed * 0.9;
      filamentGroup.rotation.x += coreRotSpeed * 0.35;
      filamentGroup.scale.set(smoothScale, smoothScale, smoothScale);

      // Calm HUD concentric ring rotations
      segRing.rotation.z += segRotSpeed;
      outerFrameRing.rotation.z -= segRotSpeed * 0.65;
      ticksMesh.rotation.z += segRotSpeed * 0.2;

      // Calm organic particle breathing (clamped, no harsh scrambling)
      coreParticles.rotation.y += coreRotSpeed;
      coreParticles.rotation.z += coreRotSpeed * 0.25;
      particleMat.opacity = smoothParticleOpacity;
      particleMat.size = smoothParticleSize;

      const posAttr = particleGeo.attributes.position;
      const posArr = posAttr.array as Float32Array;
      const breathWaveScale = Math.min(0.04, smoothWaveAmp);
      for (let i = 0; i < PARTICLE_COUNT; i++) {
        const idx = i * 3;
        const wave = Math.sin(time * 1.4 + particlePhases[i]) * breathWaveScale;
        const factor = smoothScale + wave;
        posArr[idx] = particleBase[idx] * factor;
        posArr[idx + 1] = particleBase[idx + 1] * factor;
        posArr[idx + 2] = particleBase[idx + 2] * factor;
      }
      posAttr.needsUpdate = true;

      // Update 96 radial equalizer spikes with heavy lerp smoothing
      for (let i = 0; i < SPIKE_COUNT; i++) {
        const theta = (i / SPIKE_COUNT) * Math.PI * 2;
        let targetH = 0.045 + Math.sin(time * 1.5 + theta * 3.0) * 0.018;

        if (currentState === 'listening') {
          const wave = 0.65 + 0.35 * Math.sin(theta * 5.0 - time * 2.6);
          targetH = 0.055 + smoothAudio * 0.24 * wave;
        } else if (currentState === 'thinking') {
          const pulse = 0.5 + 0.5 * Math.sin(theta * 3.0 - time * 3.4);
          targetH = 0.045 + pulse * 0.11;
        } else if (currentState === 'speaking') {
          let freqVal = smoothAudio;
          if (freqs.length > 0) {
            // Symmetric mapping across the perimeter from the lower/mid vocal spectrum
            const sym = Math.abs(((i % 48) / 48) * 2 - 1);
            const bin = Math.min(freqs.length - 1, Math.floor(sym * Math.min(20, freqs.length)));
            freqVal = freqs[bin] * 0.75 + smoothAudio * 0.25;
          }
          const smoothWave = 0.75 + 0.25 * Math.cos(theta * 6.0 + time * 2.4);
          targetH = 0.055 + freqVal * 0.28 * smoothWave;
        }

        // Clamp amplitude and smooth via 0.075 lerp
        const clampedTarget = Math.min(0.36, Math.max(0.03, targetH));
        spikeHeights[i] += (clampedTarget - spikeHeights[i]) * 0.075;

        const rBase = spikeBaseRadius + (smoothScale - 1.0) * 0.18;
        dummy.position.set(Math.cos(theta) * rBase, Math.sin(theta) * rBase, 0);
        dummy.rotation.set(0, 0, theta - Math.PI / 2);
        dummy.scale.set(1, spikeHeights[i], 1);
        dummy.updateMatrix();
        spikeMesh.setMatrixAt(i, dummy.matrix);
      }
      spikeMesh.instanceMatrix.needsUpdate = true;

      renderer.render(scene, camera);
    };

    animate();

    return () => {
      cancelAnimationFrame(animationFrameId);
      resizeObserver.disconnect();
      container.removeEventListener('pointermove', handlePointerMove);
      container.removeEventListener('pointerleave', handlePointerLeave);

      if (container.contains(renderer.domElement)) {
        container.removeChild(renderer.domElement);
      }

      innerSphereGeo.dispose();
      innerSphereMat.dispose();
      particleGeo.dispose();
      particleMat.dispose();
      glowTexture.dispose();
      filament1Geo.dispose();
      filament2Geo.dispose();
      filamentMat.dispose();
      innerHudGeo.dispose();
      innerHudMat.dispose();
      segRingGeo.dispose();
      segRingMat.dispose();
      perimeterGeo.dispose();
      perimeterMat.dispose();
      outerFrameGeo.dispose();
      outerFrameMat.dispose();
      ticksGeo.dispose();
      ticksMat.dispose();
      spikeGeo.dispose();
      spikeMat.dispose();
      renderer.dispose();
    };
  }, [isBlue]);

  return (
    <div
      ref={containerRef}
      onClick={onClick}
      className={`relative w-full h-full min-h-[300px] flex items-center justify-center cursor-pointer select-none overflow-hidden ${className}`}
      style={{ touchAction: 'none', background: isBlue ? '#05070d' : '#000000' }}
    />
  );
}
