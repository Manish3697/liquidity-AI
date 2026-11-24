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

// Procedural soft glowing circular particle texture
function createParticleTexture(): THREE.Texture {
  const canvas = document.createElement('canvas');
  canvas.width = 64;
  canvas.height = 64;
  const ctx = canvas.getContext('2d');
  if (ctx) {
    const gradient = ctx.createRadialGradient(32, 32, 0, 32, 32, 32);
    gradient.addColorStop(0, 'rgba(255, 255, 255, 1)');
    gradient.addColorStop(0.2, 'rgba(255, 255, 255, 0.85)');
    gradient.addColorStop(0.5, 'rgba(255, 255, 255, 0.25)');
    gradient.addColorStop(1, 'rgba(255, 255, 255, 0)');
    ctx.fillStyle = gradient;
    ctx.fillRect(0, 0, 64, 64);
  }
  const texture = new THREE.CanvasTexture(canvas);
  return texture;
}

// Build a circular ring with glowing points/lines
function createRingGeometry(radius: number, segments = 80): THREE.BufferGeometry {
  const points: THREE.Vector3[] = [];
  for (let i = 0; i <= segments; i++) {
    const theta = (i / segments) * Math.PI * 2;
    points.push(new THREE.Vector3(Math.cos(theta) * radius, Math.sin(theta) * radius, 0));
  }
  return new THREE.BufferGeometry().setFromPoints(points);
}

// Build segmented / dotted tech ring
function createSegmentedRingGeometry(radius: number, segments = 60, gapFraction = 0.3): THREE.BufferGeometry {
  const points: THREE.Vector3[] = [];
  const step = (Math.PI * 2) / segments;
  for (let i = 0; i < segments; i++) {
    const thetaStart = i * step;
    const thetaEnd = thetaStart + step * (1 - gapFraction);
    const subSegments = 4;
    for (let j = 0; j <= subSegments; j++) {
      const theta = thetaStart + (thetaEnd - thetaStart) * (j / subSegments);
      points.push(new THREE.Vector3(Math.cos(theta) * radius, Math.sin(theta) * radius, 0));
    }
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

    // Scene & Camera
    const scene = new THREE.Scene();
    const camera = new THREE.PerspectiveCamera(45, width / height, 0.1, 100);
    camera.position.z = 4.8;

    // Renderer
    const renderer = new THREE.WebGLRenderer({
      alpha: true,
      antialias: true,
      powerPreference: 'high-performance',
    });
    renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
    renderer.setSize(width, height);
    renderer.setClearColor(0x000000, 0);
    container.appendChild(renderer.domElement);

    // Main Hologram Root Group
    const hologramGroup = new THREE.Group();
    scene.add(hologramGroup);

    // Color definitions
    const STATE_COLORS = {
      idle: new THREE.Color(0x00f0ff), // Calm Arc Reactor Cyan
      listening: new THREE.Color(0x00e5ff), // Vibrant Electric Cyan
      thinking: new THREE.Color(0xf59e0b), // Warm Amber / Solar Gold
      speaking: new THREE.Color(0x38bdf8), // Radiant Cyan / Neon Indigo
    };

    const currentColor = STATE_COLORS[state].clone();

    // 1. Inner Wireframe Core Sphere
    const coreGeometry = new THREE.IcosahedronGeometry(0.85, 3);
    const coreMaterial = new THREE.MeshBasicMaterial({
      color: currentColor,
      wireframe: true,
      transparent: true,
      opacity: 0.65,
      blending: THREE.AdditiveBlending,
    });
    const coreMesh = new THREE.Mesh(coreGeometry, coreMaterial);
    hologramGroup.add(coreMesh);

    // Inner Glowing Solid Core
    const innerCoreGeometry = new THREE.IcosahedronGeometry(0.55, 2);
    const innerCoreMaterial = new THREE.MeshBasicMaterial({
      color: currentColor,
      transparent: true,
      opacity: 0.22,
      blending: THREE.AdditiveBlending,
    });
    const innerCoreMesh = new THREE.Mesh(innerCoreGeometry, innerCoreMaterial);
    hologramGroup.add(innerCoreMesh);

    // Center Core Light
    const coreLight = new THREE.PointLight(currentColor, 3, 8);
    hologramGroup.add(coreLight);

    // 2. Particle Swarms (Outer Shell & Inner Nebula)
    const particleTexture = createParticleTexture();

    // Outer Particle Cloud
    const outerParticleCount = 1800;
    const outerPositions = new Float32Array(outerParticleCount * 3);
    const outerBasePositions = new Float32Array(outerParticleCount * 3);
    const outerVelocities = new Float32Array(outerParticleCount * 3);

    for (let i = 0; i < outerParticleCount; i++) {
      const radius = 1.35 + Math.random() * 0.85;
      const theta = Math.random() * Math.PI * 2;
      const phi = Math.acos(2 * Math.random() - 1);

      const x = radius * Math.sin(phi) * Math.cos(theta);
      const y = radius * Math.sin(phi) * Math.sin(theta);
      const z = radius * Math.cos(phi);

      outerPositions[i * 3] = x;
      outerPositions[i * 3 + 1] = y;
      outerPositions[i * 3 + 2] = z;

      outerBasePositions[i * 3] = x;
      outerBasePositions[i * 3 + 1] = y;
      outerBasePositions[i * 3 + 2] = z;

      outerVelocities[i * 3] = (Math.random() - 0.5) * 0.002;
      outerVelocities[i * 3 + 1] = (Math.random() - 0.5) * 0.002;
      outerVelocities[i * 3 + 2] = (Math.random() - 0.5) * 0.002;
    }

    const outerParticleGeometry = new THREE.BufferGeometry();
    outerParticleGeometry.setAttribute('position', new THREE.BufferAttribute(outerPositions, 3));

    const outerParticleMaterial = new THREE.PointsMaterial({
      size: 0.045,
      map: particleTexture,
      color: currentColor,
      transparent: true,
      opacity: 0.85,
      blending: THREE.AdditiveBlending,
      depthWrite: false,
    });
    const outerParticles = new THREE.Points(outerParticleGeometry, outerParticleMaterial);
    hologramGroup.add(outerParticles);

    // Inner Particle Cloud
    const innerParticleCount = 800;
    const innerPositions = new Float32Array(innerParticleCount * 3);
    for (let i = 0; i < innerParticleCount; i++) {
      const radius = 0.2 + Math.random() * 0.65;
      const theta = Math.random() * Math.PI * 2;
      const phi = Math.acos(2 * Math.random() - 1);

      innerPositions[i * 3] = radius * Math.sin(phi) * Math.cos(theta);
      innerPositions[i * 3 + 1] = radius * Math.sin(phi) * Math.sin(theta);
      innerPositions[i * 3 + 2] = radius * Math.cos(phi);
    }

    const innerParticleGeometry = new THREE.BufferGeometry();
    innerParticleGeometry.setAttribute('position', new THREE.BufferAttribute(innerPositions, 3));

    const innerParticleMaterial = new THREE.PointsMaterial({
      size: 0.035,
      map: particleTexture,
      color: currentColor,
      transparent: true,
      opacity: 0.75,
      blending: THREE.AdditiveBlending,
      depthWrite: false,
    });
    const innerParticles = new THREE.Points(innerParticleGeometry, innerParticleMaterial);
    hologramGroup.add(innerParticles);

    // 3. Rotating Orbital Rings
    const ringGroup = new THREE.Group();
    hologramGroup.add(ringGroup);

    // Ring 1: Equatorial Ring
    const ring1Geo = createRingGeometry(1.48);
    const ring1Mat = new THREE.LineBasicMaterial({
      color: currentColor,
      transparent: true,
      opacity: 0.75,
      blending: THREE.AdditiveBlending,
    });
    const ring1 = new THREE.Line(ring1Geo, ring1Mat);
    ring1.rotation.x = Math.PI / 2;
    ringGroup.add(ring1);

    // Ring 2: Inclined Alpha Ring (45° tilt)
    const ring2Geo = createRingGeometry(1.72);
    const ring2Mat = new THREE.LineBasicMaterial({
      color: currentColor,
      transparent: true,
      opacity: 0.65,
      blending: THREE.AdditiveBlending,
    });
    const ring2 = new THREE.Line(ring2Geo, ring2Mat);
    ring2.rotation.x = Math.PI / 3.5;
    ring2.rotation.y = Math.PI / 6;
    ringGroup.add(ring2);

    // Ring 3: Inclined Beta Ring (-55° tilt)
    const ring3Geo = createRingGeometry(1.95);
    const ring3Mat = new THREE.LineBasicMaterial({
      color: currentColor,
      transparent: true,
      opacity: 0.7,
      blending: THREE.AdditiveBlending,
    });
    const ring3 = new THREE.Line(ring3Geo, ring3Mat);
    ring3.rotation.x = -Math.PI / 3;
    ring3.rotation.z = Math.PI / 4;
    ringGroup.add(ring3);

    // Ring 4: Outer Tech Segmented Ring
    const ring4Geo = createSegmentedRingGeometry(2.2, 48, 0.35);
    const ring4Mat = new THREE.LineBasicMaterial({
      color: currentColor,
      transparent: true,
      opacity: 0.55,
      blending: THREE.AdditiveBlending,
    });
    const ring4 = new THREE.LineSegments(ring4Geo, ring4Mat);
    ring4.rotation.x = Math.PI / 4;
    ring4.rotation.y = -Math.PI / 5;
    ringGroup.add(ring4);

    // 4. Soundwave Ripple Rings (Active during speaking/listening)
    const rippleCount = 3;
    const rippleMeshes: THREE.Line[] = [];
    for (let r = 0; r < rippleCount; r++) {
      const rippleGeo = createRingGeometry(1.2 + r * 0.35, 64);
      const rippleMat = new THREE.LineBasicMaterial({
        color: currentColor,
        transparent: true,
        opacity: 0,
        blending: THREE.AdditiveBlending,
      });
      const rippleMesh = new THREE.Line(rippleGeo, rippleMat);
      rippleMesh.rotation.x = Math.PI / 2;
      hologramGroup.add(rippleMesh);
      rippleMeshes.push(rippleMesh);
    }

    // Interactive Mouse / Parallax
    let targetTiltX = 0;
    let targetTiltY = 0;
    let currentTiltX = 0;
    let currentTiltY = 0;

    const handlePointerMove = (e: PointerEvent) => {
      const rect = container.getBoundingClientRect();
      const nx = ((e.clientX - rect.left) / rect.width) * 2 - 1;
      const ny = -(((e.clientY - rect.top) / rect.height) * 2 - 1);
      targetTiltX = ny * 0.35;
      targetTiltY = nx * 0.45;
    };

    const handlePointerLeave = () => {
      targetTiltX = 0;
      targetTiltY = 0;
    };

    container.addEventListener('pointermove', handlePointerMove);
    container.addEventListener('pointerleave', handlePointerLeave);

    // Resize Observer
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

    // Animation Loop
    let animationFrameId: number;
    let time = 0;
    let ripplePhase = 0;

    const animate = () => {
      animationFrameId = requestAnimationFrame(animate);

      const currentState = stateRef.current;
      const currentAudio = audioLevelRef.current || 0;
      const freqs = frequencyDataRef.current;

      time += 0.016;

      // Smooth color transition to target state color
      const targetColor = STATE_COLORS[currentState];
      currentColor.lerp(targetColor, 0.08);

      coreMaterial.color.copy(currentColor);
      innerCoreMaterial.color.copy(currentColor);
      coreLight.color.copy(currentColor);
      outerParticleMaterial.color.copy(currentColor);
      innerParticleMaterial.color.copy(currentColor);
      ring1Mat.color.copy(currentColor);
      ring2Mat.color.copy(currentColor);
      ring3Mat.color.copy(currentColor);
      ring4Mat.color.copy(currentColor);

      // Smooth mouse tilt parallax
      currentTiltX += (targetTiltX - currentTiltX) * 0.06;
      currentTiltY += (targetTiltY - currentTiltY) * 0.06;
      hologramGroup.rotation.x = currentTiltX;
      hologramGroup.rotation.y = currentTiltY + time * 0.15;

      // Floating vertical bobbing motion
      hologramGroup.position.y = Math.sin(time * 1.5) * 0.06;

      // ── STATE ANIMATION DYNAMICS ────────────────────────────────────

      if (currentState === 'thinking') {
        // Fast energetic spinning with golden pulses
        const spinSpeed = 3.8;
        coreMesh.rotation.y += 0.035 * spinSpeed;
        coreMesh.rotation.x += 0.015 * spinSpeed;
        ring1.rotation.z += 0.04 * spinSpeed;
        ring2.rotation.x -= 0.035 * spinSpeed;
        ring3.rotation.y += 0.045 * spinSpeed;
        ring4.rotation.z -= 0.02 * spinSpeed;
        innerParticles.rotation.y += 0.025 * spinSpeed;

        // Warm pulsing expansion
        const pulse = Math.sin(time * 7.5) * 0.12 + 1.05;
        coreMesh.scale.set(pulse, pulse, pulse);
        innerCoreMesh.scale.set(pulse * 1.15, pulse * 1.15, pulse * 1.15);
        coreLight.intensity = 3.5 + Math.sin(time * 10) * 1.2;

        // Flare particle glow
        outerParticleMaterial.size = 0.055 + Math.sin(time * 6) * 0.015;
        outerParticleMaterial.opacity = 0.95;

      } else if (currentState === 'listening') {
        // Expands and vibrates in real-time with microphone volume (Web Audio API)
        coreMesh.rotation.y += 0.012;
        ring1.rotation.z += 0.014;
        ring2.rotation.x -= 0.01;
        ring3.rotation.y += 0.015;
        ring4.rotation.z -= 0.008;

        // Audio reactivity: scale core proportionally to decibels/volume
        const audioScale = 1.0 + currentAudio * 0.75 + Math.sin(time * 3) * 0.04;
        coreMesh.scale.lerp(new THREE.Vector3(audioScale, audioScale, audioScale), 0.25);
        innerCoreMesh.scale.lerp(new THREE.Vector3(audioScale * 0.9, audioScale * 0.9, audioScale * 0.9), 0.25);

        // Core light flares with voice amplitude
        coreLight.intensity = 2.5 + currentAudio * 4.5;
        outerParticleMaterial.opacity = 0.8 + currentAudio * 0.2;
        outerParticleMaterial.size = 0.045 + currentAudio * 0.035;

        // Displace particles on audio level
        const posAttr = outerParticleGeometry.attributes.position;
        const posArray = posAttr.array as Float32Array;
        for (let i = 0; i < outerParticleCount; i++) {
          const idx = i * 3;
          const bx = outerBasePositions[idx];
          const by = outerBasePositions[idx + 1];
          const bz = outerBasePositions[idx + 2];
          const disp = 1.0 + currentAudio * 0.5 + Math.sin(time * 4 + i) * 0.03;
          posArray[idx] = bx * disp;
          posArray[idx + 1] = by * disp;
          posArray[idx + 2] = bz * disp;
        }
        posAttr.needsUpdate = true;

      } else if (currentState === 'speaking') {
        // Ripples dynamically in sync with outgoing audio frequencies
        coreMesh.rotation.y += 0.018;
        ring1.rotation.z += 0.02;
        ring2.rotation.x -= 0.015;
        ring3.rotation.y += 0.022;
        ring4.rotation.z -= 0.01;

        // Frequency modulated rhythmic waves
        const freqAvg = freqs.length > 0
          ? freqs.reduce((a, b) => a + b, 0) / freqs.length
          : Math.sin(time * 6) * 0.3 + 0.5;

        const speakScale = 1.0 + freqAvg * 0.35 + Math.sin(time * 8) * 0.05;
        coreMesh.scale.lerp(new THREE.Vector3(speakScale, speakScale, speakScale), 0.2);

        // Dynamic concentric ripple wave propagation
        ripplePhase += 0.05;
        rippleMeshes.forEach((mesh, index) => {
          const rMat = mesh.material as THREE.LineBasicMaterial;
          rMat.color.copy(currentColor);
          const phaseOffset = (ripplePhase + index * 0.35) % 1.0;
          const rScale = 1.0 + phaseOffset * 1.4;
          mesh.scale.set(rScale, rScale, rScale);
          rMat.opacity = Math.max(0, (1.0 - phaseOffset) * (0.4 + freqAvg * 0.6));
        });

        // Frequency ripples on outer particle shell
        const posAttr = outerParticleGeometry.attributes.position;
        const posArray = posAttr.array as Float32Array;
        for (let i = 0; i < outerParticleCount; i++) {
          const idx = i * 3;
          const bx = outerBasePositions[idx];
          const by = outerBasePositions[idx + 1];
          const bz = outerBasePositions[idx + 2];
          const freqSample = freqs[i % Math.max(1, freqs.length)] || 0.3;
          const wave = Math.sin(time * 12 + (bx + by + bz) * 2.5) * 0.08 * (0.4 + freqSample);
          posArray[idx] = bx * (1.0 + wave);
          posArray[idx + 1] = by * (1.0 + wave);
          posArray[idx + 2] = bz * (1.0 + wave);
        }
        posAttr.needsUpdate = true;

      } else {
        // IDLE: Calm cyan breathing glow
        coreMesh.rotation.y += 0.006;
        coreMesh.rotation.x += 0.003;
        ring1.rotation.z += 0.007;
        ring2.rotation.x -= 0.005;
        ring3.rotation.y += 0.008;
        ring4.rotation.z -= 0.004;
        innerParticles.rotation.y += 0.004;

        // Calm breathing pulse (sinusoidal)
        const breathe = 1.0 + Math.sin(time * 2.0) * 0.035;
        coreMesh.scale.set(breathe, breathe, breathe);
        innerCoreMesh.scale.set(breathe * 0.95, breathe * 0.95, breathe * 0.95);
        coreLight.intensity = 2.2 + Math.sin(time * 2.0) * 0.5;

        outerParticleMaterial.size = 0.045;
        outerParticleMaterial.opacity = 0.8;

        // Fade out ripple rings in idle
        rippleMeshes.forEach((mesh) => {
          const rMat = mesh.material as THREE.LineBasicMaterial;
          rMat.opacity = Math.max(0, rMat.opacity - 0.05);
        });

        // Gently relax particles toward base positions
        const posAttr = outerParticleGeometry.attributes.position;
        const posArray = posAttr.array as Float32Array;
        for (let i = 0; i < outerParticleCount; i++) {
          const idx = i * 3;
          posArray[idx] += (outerBasePositions[idx] - posArray[idx]) * 0.08;
          posArray[idx + 1] += (outerBasePositions[idx + 1] - posArray[idx + 1]) * 0.08;
          posArray[idx + 2] += (outerBasePositions[idx + 2] - posArray[idx + 2]) * 0.08;
        }
        posAttr.needsUpdate = true;
      }

      renderer.render(scene, camera);
    };

    animate();

    // Cleanup on unmount
    return () => {
      cancelAnimationFrame(animationFrameId);
      resizeObserver.disconnect();
      container.removeEventListener('pointermove', handlePointerMove);
      container.removeEventListener('pointerleave', handlePointerLeave);

      if (container.contains(renderer.domElement)) {
        container.removeChild(renderer.domElement);
      }

      coreGeometry.dispose();
      coreMaterial.dispose();
      innerCoreGeometry.dispose();
      innerCoreMaterial.dispose();
      outerParticleGeometry.dispose();
      outerParticleMaterial.dispose();
      innerParticleGeometry.dispose();
      innerParticleMaterial.dispose();
      ring1Geo.dispose();
      ring1Mat.dispose();
      ring2Geo.dispose();
      ring2Mat.dispose();
      ring3Geo.dispose();
      ring3Mat.dispose();
      ring4Geo.dispose();
      ring4Mat.dispose();
      rippleMeshes.forEach((m) => {
        m.geometry.dispose();
        (m.material as THREE.Material).dispose();
      });
      particleTexture.dispose();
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
