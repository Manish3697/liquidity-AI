import { useEffect, useRef } from 'react';
import * as THREE from 'three';

export type HologramState = 'idle' | 'listening' | 'thinking' | 'speaking';

export interface HologramCoreProps {
  state?: HologramState;
  audioLevel?: number; // 0.0 to 1.0
  frequencyData?: number[]; // Array of normalized frequency values
  className?: string;
  onClick?: () => void;
}

const ORB_VERTEX_SHADER = /* glsl */ `
  uniform float uTime;
  uniform float uWaveAmp;
  uniform float uWaveFreq;

  varying vec3 vNormal;
  varying vec3 vViewDir;
  varying float vDisplacement;

  void main() {
    // Smooth low-frequency organic wave displacement (Spotify/Siri calm fluid motion)
    float w1 = sin(position.x * uWaveFreq + uTime * 1.15) * cos(position.y * uWaveFreq - uTime * 0.85);
    float w2 = sin(position.z * (uWaveFreq * 0.82) + uTime * 0.95) * cos(position.x * (uWaveFreq * 0.68) + uTime * 0.65);
    float w3 = cos(position.y * (uWaveFreq * 0.55) - uTime * 0.72);
    float displacement = (w1 * 0.52 + w2 * 0.34 + w3 * 0.14) * uWaveAmp;

    vec3 displacedPosition = position + normal * displacement;

    vec4 mvPosition = modelViewMatrix * vec4(displacedPosition, 1.0);
    vNormal = normalize(normalMatrix * normal);
    vViewDir = normalize(-mvPosition.xyz);
    vDisplacement = displacement;

    gl_Position = projectionMatrix * mvPosition;
  }
`;

const ORB_FRAGMENT_SHADER = /* glsl */ `
  uniform float uGlowIntensity;
  uniform float uBrightness;

  varying vec3 vNormal;
  varying vec3 vViewDir;
  varying float vDisplacement;

  void main() {
    vec3 N = normalize(vNormal);
    vec3 V = normalize(vViewDir);

    // Soft Fresnel rim luminescence
    float ndotv = max(dot(N, V), 0.0);
    float fresnel = pow(1.0 - ndotv, 2.35);

    // Gentle directional studio sheen across the obsidian orb
    float studioLight = smoothstep(-0.35, 0.88, dot(N, normalize(vec3(0.35, 0.55, 0.75))));

    vec3 obsidianCore = vec3(0.055, 0.055, 0.068);
    vec3 softPearl = vec3(0.28, 0.28, 0.32);
    vec3 crispWhite = vec3(1.0, 1.0, 1.0);

    float waveHighlight = clamp(vDisplacement * 4.5 + 0.35, 0.0, 1.0);
    vec3 surface = mix(obsidianCore, softPearl, studioLight * 0.45 + waveHighlight * 0.3);

    vec3 color = mix(surface, crispWhite, clamp(fresnel * uGlowIntensity, 0.0, 1.0)) * uBrightness;
    float alpha = clamp(0.84 + fresnel * 0.16, 0.0, 1.0);

    gl_FragColor = vec4(color, alpha);
  }
`;

const HALO_VERTEX_SHADER = /* glsl */ `
  varying vec3 vNormal;
  varying vec3 vViewDir;

  void main() {
    vec4 mvPosition = modelViewMatrix * vec4(position, 1.0);
    vNormal = normalize(normalMatrix * normal);
    vViewDir = normalize(-mvPosition.xyz);
    gl_Position = projectionMatrix * mvPosition;
  }
`;

const HALO_FRAGMENT_SHADER = /* glsl */ `
  uniform float uHaloOpacity;

  varying vec3 vNormal;
  varying vec3 vViewDir;

  void main() {
    vec3 N = normalize(vNormal);
    vec3 V = normalize(vViewDir);
    // BackSide sphere: edge falloff creates a soft radial monochrome aura
    float intensity = pow(0.62 - dot(N, V), 3.2);
    float alpha = clamp(intensity, 0.0, 1.0) * uHaloOpacity;
    gl_FragColor = vec4(vec3(1.0), alpha);
  }
`;

function createSoftDustTexture(): THREE.Texture {
  const canvas = document.createElement('canvas');
  canvas.width = 64;
  canvas.height = 64;
  const ctx = canvas.getContext('2d');
  if (ctx) {
    const gradient = ctx.createRadialGradient(32, 32, 0, 32, 32, 32);
    gradient.addColorStop(0, 'rgba(255, 255, 255, 0.9)');
    gradient.addColorStop(0.35, 'rgba(255, 255, 255, 0.35)');
    gradient.addColorStop(1, 'rgba(255, 255, 255, 0)');
    ctx.fillStyle = gradient;
    ctx.fillRect(0, 0, 64, 64);
  }
  return new THREE.CanvasTexture(canvas);
}

function createSmoothRingGeometry(radius: number, segments = 128): THREE.BufferGeometry {
  const points: THREE.Vector3[] = [];
  for (let i = 0; i <= segments; i++) {
    const theta = (i / segments) * Math.PI * 2;
    points.push(new THREE.Vector3(Math.cos(theta) * radius, Math.sin(theta) * radius, 0));
  }
  return new THREE.BufferGeometry().setFromPoints(points);
}

export function HologramCore({
  state = 'idle',
  audioLevel = 0,
  frequencyData = [],
  className = '',
  onClick,
}: HologramCoreProps) {
  const containerRef = useRef<HTMLDivElement>(null);
  const stateRef = useRef<HologramState>(state);
  const audioLevelRef = useRef<number>(audioLevel);
  const frequencyDataRef = useRef<number[]>(frequencyData);

  stateRef.current = state;
  audioLevelRef.current = audioLevel;
  frequencyDataRef.current = frequencyData;

  useEffect(() => {
    const container = containerRef.current;
    if (!container) return;

    const width = container.clientWidth || 400;
    const height = container.clientHeight || 400;

    const scene = new THREE.Scene();
    const camera = new THREE.PerspectiveCamera(42, width / height, 0.1, 100);
    camera.position.z = 4.6;

    const renderer = new THREE.WebGLRenderer({
      alpha: true,
      antialias: true,
      powerPreference: 'high-performance',
    });
    renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
    renderer.setSize(width, height);
    renderer.setClearColor(0x000000, 0);
    container.appendChild(renderer.domElement);

    const orbGroup = new THREE.Group();
    scene.add(orbGroup);

    // 1. High-subdivision smooth organic luminous orb
    const orbUniforms = {
      uTime: { value: 0 },
      uWaveAmp: { value: 0.018 },
      uWaveFreq: { value: 2.0 },
      uGlowIntensity: { value: 1.0 },
      uBrightness: { value: 1.0 },
    };

    const orbGeometry = new THREE.SphereGeometry(1.06, 96, 96);
    const orbMaterial = new THREE.ShaderMaterial({
      uniforms: orbUniforms,
      vertexShader: ORB_VERTEX_SHADER,
      fragmentShader: ORB_FRAGMENT_SHADER,
      transparent: true,
    });
    const orbMesh = new THREE.Mesh(orbGeometry, orbMaterial);
    orbGroup.add(orbMesh);

    // 2. Soft outer Fresnel atmospheric aura halo
    const haloUniforms = {
      uHaloOpacity: { value: 0.22 },
    };
    const haloGeometry = new THREE.SphereGeometry(1.42, 64, 64);
    const haloMaterial = new THREE.ShaderMaterial({
      uniforms: haloUniforms,
      vertexShader: HALO_VERTEX_SHADER,
      fragmentShader: HALO_FRAGMENT_SHADER,
      side: THREE.BackSide,
      transparent: true,
      blending: THREE.AdditiveBlending,
      depthWrite: false,
    });
    const haloMesh = new THREE.Mesh(haloGeometry, haloMaterial);
    orbGroup.add(haloMesh);

    // 3. Minimal calm equatorial halo ring
    const ringGeo = createSmoothRingGeometry(1.56, 128);
    const ringMat = new THREE.LineBasicMaterial({
      color: 0xffffff,
      transparent: true,
      opacity: 0.12,
    });
    const ringMesh = new THREE.Line(ringGeo, ringMat);
    ringMesh.rotation.x = Math.PI / 2.25;
    orbGroup.add(ringMesh);

    // 4. Subtle slow-drifting monochrome ambient motes
    const dustTexture = createSoftDustTexture();
    const dustCount = 160;
    const dustPositions = new Float32Array(dustCount * 3);
    const dustBasePositions = new Float32Array(dustCount * 3);

    for (let i = 0; i < dustCount; i++) {
      const radius = 1.45 + Math.random() * 0.9;
      const theta = Math.random() * Math.PI * 2;
      const phi = Math.acos(2 * Math.random() - 1);
      const x = radius * Math.sin(phi) * Math.cos(theta);
      const y = radius * Math.sin(phi) * Math.sin(theta);
      const z = radius * Math.cos(phi);
      dustPositions[i * 3] = x;
      dustPositions[i * 3 + 1] = y;
      dustPositions[i * 3 + 2] = z;
      dustBasePositions[i * 3] = x;
      dustBasePositions[i * 3 + 1] = y;
      dustBasePositions[i * 3 + 2] = z;
    }

    const dustGeo = new THREE.BufferGeometry();
    dustGeo.setAttribute('position', new THREE.BufferAttribute(dustPositions, 3));
    const dustMat = new THREE.PointsMaterial({
      size: 0.032,
      map: dustTexture,
      color: 0xffffff,
      transparent: true,
      opacity: 0.22,
      blending: THREE.AdditiveBlending,
      depthWrite: false,
    });
    const dustPoints = new THREE.Points(dustGeo, dustMat);
    orbGroup.add(dustPoints);

    // Gentle pointer parallax
    let targetTiltX = 0;
    let targetTiltY = 0;
    let currentTiltX = 0;
    let currentTiltY = 0;

    const handlePointerMove = (e: PointerEvent) => {
      const rect = container.getBoundingClientRect();
      const nx = ((e.clientX - rect.left) / rect.width) * 2 - 1;
      const ny = -(((e.clientY - rect.top) / rect.height) * 2 - 1);
      targetTiltX = ny * 0.16;
      targetTiltY = nx * 0.22;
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

    // Ultra-smooth damped animation state
    let animationFrameId: number;
    let time = 0;
    let smoothAudio = 0;
    let smoothLowFreq = 0;
    let smoothScale = 1;
    let smoothWaveAmp = 0.018;
    let smoothWaveFreq = 2.0;
    let smoothGlow = 1.0;
    let smoothBrightness = 1.0;
    let smoothHalo = 0.22;
    let smoothRingOpacity = 0.12;

    const animate = () => {
      animationFrameId = requestAnimationFrame(animate);

      const currentState = stateRef.current;
      const rawAudio = audioLevelRef.current || 0;
      const freqs = frequencyDataRef.current;

      // Compute calm low-frequency bass energy (bins 0-7) for Spotify-like wave modulation
      let lowBand = 0;
      const bandCount = Math.min(8, freqs.length);
      if (bandCount > 0) {
        for (let i = 0; i < bandCount; i++) {
          lowBand += freqs[i];
        }
        lowBand /= bandCount;
      }

      // Heavy lerp damping so transitions and audio motion never jitter
      smoothAudio += (rawAudio - smoothAudio) * 0.06;
      smoothLowFreq += (lowBand - smoothLowFreq) * 0.06;

      time += 0.016;

      // Calm pointer tilt + slow steady rotation
      currentTiltX += (targetTiltX - currentTiltX) * 0.04;
      currentTiltY += (targetTiltY - currentTiltY) * 0.04;
      orbGroup.rotation.x = currentTiltX;
      orbGroup.rotation.y = currentTiltY + time * 0.075;
      orbGroup.position.y = Math.sin(time * 0.9) * 0.035;

      // State targets (all serene monochrome white/obsidian)
      let targetScale = 1.0 + Math.sin(time * 1.1) * 0.025;
      let targetWaveAmp = 0.016;
      let targetWaveFreq = 1.95;
      let targetGlow = 0.95;
      let targetBrightness = 0.96;
      let targetHalo = 0.20;
      let targetRingOpacity = 0.11;
      let rotStep = 0.002;

      if (currentState === 'listening') {
        targetScale = 1.03 + smoothAudio * 0.16 + Math.sin(time * 1.4) * 0.02;
        targetWaveAmp = 0.026 + smoothAudio * 0.075;
        targetWaveFreq = 2.25;
        targetGlow = 1.15 + smoothAudio * 0.45;
        targetBrightness = 1.04 + smoothAudio * 0.12;
        targetHalo = 0.28 + smoothAudio * 0.22;
        targetRingOpacity = 0.18 + smoothAudio * 0.2;
        rotStep = 0.003;
      } else if (currentState === 'thinking') {
        targetScale = 1.0 + Math.sin(time * 1.7) * 0.032;
        targetWaveAmp = 0.032;
        targetWaveFreq = 2.45;
        targetGlow = 1.08 + Math.sin(time * 2.0) * 0.15;
        targetBrightness = 0.98 + Math.sin(time * 2.0) * 0.06;
        targetHalo = 0.24 + Math.sin(time * 2.0) * 0.06;
        targetRingOpacity = 0.16 + Math.sin(time * 2.0) * 0.05;
        rotStep = 0.0042;
      } else if (currentState === 'speaking') {
        const energy = Math.max(smoothAudio, smoothLowFreq * 0.9);
        targetScale = 1.02 + energy * 0.15 + Math.sin(time * 1.6) * 0.018;
        targetWaveAmp = 0.036 + energy * 0.095;
        targetWaveFreq = 2.15 + smoothLowFreq * 0.55;
        targetGlow = 1.15 + energy * 0.42;
        targetBrightness = 1.02 + energy * 0.12;
        targetHalo = 0.26 + energy * 0.24;
        targetRingOpacity = 0.16 + energy * 0.2;
        rotStep = 0.0032;
      }

      // Smooth lerp every visual parameter
      smoothScale += (targetScale - smoothScale) * 0.05;
      smoothWaveAmp += (targetWaveAmp - smoothWaveAmp) * 0.055;
      smoothWaveFreq += (targetWaveFreq - smoothWaveFreq) * 0.04;
      smoothGlow += (targetGlow - smoothGlow) * 0.05;
      smoothBrightness += (targetBrightness - smoothBrightness) * 0.05;
      smoothHalo += (targetHalo - smoothHalo) * 0.05;
      smoothRingOpacity += (targetRingOpacity - smoothRingOpacity) * 0.05;

      orbMesh.rotation.y += rotStep;
      orbMesh.scale.set(smoothScale, smoothScale, smoothScale);

      const haloScale = smoothScale * 1.02;
      haloMesh.scale.set(haloScale, haloScale, haloScale);

      ringMesh.rotation.z += rotStep * 0.8;
      ringMesh.scale.set(
        1.0 + (smoothScale - 1.0) * 0.7,
        1.0 + (smoothScale - 1.0) * 0.7,
        1.0,
      );
      ringMat.opacity = smoothRingOpacity;

      orbUniforms.uTime.value = time;
      orbUniforms.uWaveAmp.value = smoothWaveAmp;
      orbUniforms.uWaveFreq.value = smoothWaveFreq;
      orbUniforms.uGlowIntensity.value = smoothGlow;
      orbUniforms.uBrightness.value = smoothBrightness;
      haloUniforms.uHaloOpacity.value = smoothHalo;

      // Gentle ambient dust drift
      dustPoints.rotation.y -= 0.0012;
      const posAttr = dustGeo.attributes.position;
      const posArray = posAttr.array as Float32Array;
      const dustScale = 1.0 + (smoothScale - 1.0) * 0.55;
      for (let i = 0; i < dustCount; i++) {
        const idx = i * 3;
        const drift = Math.sin(time * 0.7 + i * 0.35) * 0.025;
        posArray[idx] = dustBasePositions[idx] * (dustScale + drift);
        posArray[idx + 1] = dustBasePositions[idx + 1] * (dustScale + drift);
        posArray[idx + 2] = dustBasePositions[idx + 2] * (dustScale + drift);
      }
      posAttr.needsUpdate = true;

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

      orbGeometry.dispose();
      orbMaterial.dispose();
      haloGeometry.dispose();
      haloMaterial.dispose();
      ringGeo.dispose();
      ringMat.dispose();
      dustGeo.dispose();
      dustMat.dispose();
      dustTexture.dispose();
      renderer.dispose();
    };
  }, []);

  return (
    <div
      ref={containerRef}
      onClick={onClick}
      className={`relative w-full h-full min-h-[300px] flex items-center justify-center cursor-pointer select-none overflow-hidden ${className}`}
      style={{ touchAction: 'none' }}
    />
  );
}
