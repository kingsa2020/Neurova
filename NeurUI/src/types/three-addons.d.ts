/**
 * three addons 最小类型声明：本仓只消费后处理三件套的构造/AddPass/尺寸/释放，
 * 不把 three 的完整 addons 类型面拖进构建。运行实现仍来自 three 包。
 */
declare module 'three/addons/postprocessing/EffectComposer.js' {
  export class EffectComposer {
    constructor(renderer: unknown)
    addPass(pass: unknown): void
    setSize(width: number, height: number): void
    dispose(): void
  }
}

declare module 'three/addons/postprocessing/RenderPass.js' {
  export class RenderPass {
    constructor(scene: unknown, camera: unknown)
  }
}

declare module 'three/addons/postprocessing/UnrealBloomPass.js' {
  export class UnrealBloomPass {
    constructor(resolution: unknown, strength?: number, radius?: number, threshold?: number)
    setSize(width: number, height: number): void
    dispose(): void
  }
}
