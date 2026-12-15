/**
 * GraphExplorer3D — 画布撑满＋全节点入视 契约测试。
 *
 * 缺陷面（用户实测两症）：
 *  1. 全屏后只有上半屏是画布：`.explorer3d-canvas` 无 flex:1/显式高，高度靠库内联
 *     内容撑，父级在全屏长高后它不跟随 ⇒ 下半屏空。尺寸属 CSS 布局，jsdom 无排版
 *     引擎量不到，落浏览器活体；本档钉与之联动的行为面——resize 必须重测量容器。
 *  2. 没有展示全部节点：相机固定 z:320、无 zoomToFit，力导布局铺开后的包围盒超出
 *     视口 ⇒ 节点细小且边缘被裁。行为判据＝数据到位引擎冷却后必须 zoomToFit，
 *     且 resize（全屏切换会派发）后必须重新 fit。
 *  3. 点画布空白＝刷新图谱：onBackgroundClick 无条件 resetToFull→refetch，全图态
 *     点空白也重拉整图；且经 prop 聚焦时退出请求读到陈旧 focusId，连「回到全图」
 *     都退不出去。行为判据＝全图态点空白零请求；聚焦视图退出请求不带 focus。
 *
 * 重依赖（3d-force-graph/three/WebGL）以桩隔离；红须落在行为断言（zoomToFit 零调用），
 * 非 import/collection error。
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'

const { graphState } = vi.hoisted(() => ({
  graphState: { instances: [] as any[] },
}))

vi.mock('3d-force-graph', () => {
  const chainOnly = [
    'backgroundColor', 'nodeThreeObjectExtend', 'nodeLabel',
    'linkColor', 'linkWidth', 'linkOpacity', 'linkCurvature',
    'linkDirectionalParticles', 'linkDirectionalParticleSpeed',
    'linkDirectionalParticleWidth', 'linkDirectionalParticleColor', 'lights',
    'linkDirectionalParticleThreeObject', 'linkDirectionalParticleOffset',
    'linkVisibility',
  ]
  class ForceGraph3D {
    el: any
    calls: Record<string, any[]>
    sceneObj: any
    _nodeThreeObjectCb: any
    _onEngineStopCb: any
    _onNodeClickCb: any
    _onNodeHoverCb: any
    _onBackgroundClickCb: any
    _linkColorCb: any
    _linkVisibilityCb: any
    constructor(el: any) {
      this.el = el
      this.calls = {
        width: [], height: [], zoomToFit: [], graphData: [], cameraPosition: [], backgroundColor: [],
        sceneAdd: [], sceneRemove: [],
      }
      this.sceneObj = {
        fog: null,
        add: (obj: any) => { this.calls.sceneAdd.push(obj) },
        remove: (obj: any) => { this.calls.sceneRemove.push(obj) },
      }
      for (const m of chainOnly) (this as any)[m] = (value: any) => {
        (this.calls[m] ??= []).push(value)
        return this
      }
      ;(this as any).linkColor = (cb?: any) => {
        if (cb === undefined) return this._linkColorCb
        this._linkColorCb = cb
        ;(this.calls.linkColor ??= []).push(cb)
        return this
      }
      ;(this as any).linkVisibility = (cb?: any) => {
        if (cb === undefined) return this._linkVisibilityCb
        this._linkVisibilityCb = cb
        ;(this.calls.linkVisibility ??= []).push(cb)
        return this
      }
      ;(this as any).scene = () => this.sceneObj
      ;(this as any).onNodeHover = (cb?: any) => {
        if (cb === undefined) return this._onNodeHoverCb
        this._onNodeHoverCb = cb
        return this
      }
      ;(this as any).backgroundColor = (v: string) => {
        this.calls.backgroundColor.push(v)
        return this
      }
      ;(this as any).nodeThreeObject = (cb?: any) => {
        if (cb === undefined) return this._nodeThreeObjectCb
        this._nodeThreeObjectCb = cb
        return this
      }
      ;(this as any).onEngineStop = (cb: any) => { this._onEngineStopCb = cb; return this }
      ;(this as any).onNodeClick = (cb?: any) => {
        if (cb === undefined) return this._onNodeClickCb
        this._onNodeClickCb = cb
        return this
      }
      ;(this as any).onBackgroundClick = (cb?: any) => {
        if (cb === undefined) return this._onBackgroundClickCb
        this._onBackgroundClickCb = cb
        return this
      }
      ;(this as any).width = (v: number) => { this.calls.width.push(v); return this }
      ;(this as any).height = (v: number) => { this.calls.height.push(v); return this }
      ;(this as any).graphData = (d: any) => { this.calls.graphData.push(d); return this }
      ;(this as any).cameraPosition = (p: any) => { this.calls.cameraPosition.push(p); return this }
      ;(this as any).zoomToFit = (...args: any[]) => { this.calls.zoomToFit.push(args); return this }
      ;(this as any)._destructor = () => {}
      graphState.instances.push(this)
    }
  }
  return { default: ForceGraph3D }
})

vi.mock('three', () => {
  class Light { constructor(..._args: any[]) {} }
  class Group {
    children: any[] = []
    add(child: any) { this.children.push(child) }
    remove(child: any) { this.children = this.children.filter((item) => item !== child) }
  }
  class Sprite {
    isSprite = true
    material: any
    scale = {
      x: 0, y: 0, z: 0,
      set(x: number, y: number, z: number) { this.x = x; this.y = y; this.z = z },
    }
    position = { set() {} }
    constructor(material?: any) { this.material = material }
  }
  class BufferGeometry {
    points: any[] = []
    attributes: Record<string, any> = {}
    setFromPoints(points: any[]) { this.points = points }
    setAttribute(name: string, attr: any) { this.attributes[name] = attr }
    dispose() {}
  }
  class BufferAttribute {
    needsUpdate = false
    constructor(public array: any, public itemSize: number) {}
  }
  class LineBasicMaterial {
    constructor(public opts?: any) {}
    dispose() {}
  }
  class LineLoop {
    isLineLoop = true
    rotation = { x: 0, y: 0, z: 0 }
    constructor(public geometry?: any, public material?: any) {}
  }
  class FogExp2 {
    constructor(public color?: any, public density?: number) {}
  }
  class Mesh {
    constructor(public geometry?: any, public material?: any) {}
  }
  class PlaneGeometry {
    type = 'PlaneGeometry'
    constructor(public width?: number, public height?: number) {}
  }
  class BoxGeometry {
    type = 'BoxGeometry'
    constructor(public width?: number, public height?: number, public depth?: number) {}
  }
  class Vector2 {
    constructor(public x?: number, public y?: number) {}
  }
  class LatheGeometry {
    type = 'LatheGeometry'
    userData: any = {}
    constructor(public points?: any[], public segments?: number) {}
    rotateX() { return this }
  }
  return {
    Group,
    SphereGeometry: class {},
    MeshStandardMaterial: class {},
    MeshBasicMaterial: class { constructor(opts: any = {}) { Object.assign(this, opts) } },
    Mesh,
    PointsMaterial: class { constructor(opts: any = {}) { Object.assign(this, opts) } },
    Points: class { isPoints = true; constructor(public geometry?: any, public material?: any) {} },
    BufferAttribute,
    PlaneGeometry,
    BoxGeometry,
    Vector2,
    LatheGeometry,
    SpriteMaterial: class { constructor(public opts?: any) {} },
    Sprite,
    CanvasTexture: class { needsUpdate = false },
    BufferGeometry,
    LineBasicMaterial,
    LineLoop,
    FogExp2,
    AmbientLight: Light,
    DirectionalLight: Light,
    PointLight: Light,
    BackSide: 1,
    DoubleSide: 2,
    AdditiveBlending: 2,
  }
})

const { requestGet } = vi.hoisted(() => ({ requestGet: vi.fn() }))
vi.mock('@/api', () => ({
  request: { get: requestGet, post: vi.fn(), put: vi.fn(), delete: vi.fn() },
}))

vi.mock('ant-design-vue', () => ({
  message: { success: vi.fn(), error: vi.fn(), info: vi.fn(), warning: vi.fn() },
}))

import GraphExplorer3D from '@/pages/graph-workbench/GraphExplorer3D.vue'

const i18n = createI18n({
  legacy: false,
  locale: 'zh-CN',
  missingWarn: false,
  fallbackWarn: false,
  messages: {
    'zh-CN': {
      knowledge: {
        workbenchFocus: '焦点节点 ID', workbenchHops: '跳数',
        workbenchFullGraph: '回到全图', workbenchFilterTypes: '类型',
        workbenchTruncatedHint: '共 {total} 节点',
      },
      common: { refresh: '刷新', error: '操作失败', noData: '暂无数据' },
    },
  },
})

const passthrough = { template: '<div class="ant-stub"><slot /></div>' }
const antStubs = Object.fromEntries(
  ['a-input', 'a-select', 'a-select-option', 'a-tag', 'a-empty']
    .map((name) => [name, passthrough]),
)

const subgraphFixture = {
  nodes: [
    { id: 'n1', label: 'Alpha', type: 'concept' },
    { id: 'n2', label: 'Beta', type: 'person' },
    { id: 'n3', label: 'Gamma', type: 'concept' },
  ],
  edges: [
    { source: 'n1', target: 'n2', relation: 'rel' },
    { source: 'n2', target: 'n3', relation: 'rel' },
  ],
  total_nodes: 3,
  truncated: false,
}

async function mountExplorer(
  fixture: any = subgraphFixture,
  extraProps: Record<string, unknown> = {},
) {
  requestGet.mockResolvedValue(fixture)
  const wrapper = mount(GraphExplorer3D, {
    props: { agentId: 'agent-1', ...extraProps },
    global: {
      plugins: [i18n],
      stubs: {
        GlassButton: { template: '<button class="glass-btn-stub"><slot /></button>' },
        ...antStubs,
      },
    },
  })
  await flushPromises()
  return wrapper
}

function lastGraph() {
  return graphState.instances[graphState.instances.length - 1]
}

function stubContainerSize(wrapper: ReturnType<typeof mount>, w: number, h: number) {
  const el = wrapper.find('.explorer3d-canvas').element as HTMLElement
  Object.defineProperty(el, 'clientWidth', { value: w, configurable: true })
  Object.defineProperty(el, 'clientHeight', { value: h, configurable: true })
  return el
}

// jsdom 无 canvas 2D 实现：星芒/标签/星云纹理只验对象装配，不验像素。
beforeEach(() => {
  const gradient = { addColorStop: () => {} }
  const ctx = {
    measureText: () => ({ width: 120 }),
    createRadialGradient: () => gradient,
    createLinearGradient: () => gradient,
    beginPath: () => {}, arc: () => {}, fill: () => {},
    save: () => {}, restore: () => {}, translate: () => {}, rotate: () => {},
    moveTo: () => {}, lineTo: () => {}, closePath: () => {}, fillText: () => {},
    fillRect: () => {},
  }
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(ctx as any)
})

describe('GraphExplorer3D 星系外观', () => {
  it('不铺星点；星云是挂在 3D 场景里的 Sprite 组（随视角视差）', async () => {
    const wrapper = await mountExplorer()
    expect(wrapper.find('.explorer3d-stage').exists()).toBe(true)
    // 背景不允许再有星点层/银河背景组件
    expect(wrapper.find('.galaxy-stub').exists()).toBe(false)
    expect(wrapper.find('.explorer3d-nebula').exists()).toBe(false)
    const g = lastGraph()
    expect(g.calls.backgroundColor.at(-1)).toBe('rgba(0,0,0,0)')
    // 星云/轨道环都挂在 Three 场景，不是 CSS 背景；相机转动时产生视差
    const groups = g.calls.sceneAdd
    const nebula = groups.find((gr: any) => gr.children?.some((c: any) => c.isSprite))
    const orbit = groups.find((gr: any) => gr.children?.some((c: any) => c.isLineLoop))
    expect(nebula, '缺少 3D 星云 Sprite 组').toBeTruthy()
    expect(orbit, '缺少 3D 轨道环').toBeTruthy()
    const burst = groups.find((gr: any) => gr.children?.some((c: any) => c.isPoints))
    expect(burst, '缺少径向入场光点').toBeTruthy()
    expect(nebula.children.filter((c: any) => c.isSprite).length).toBeGreaterThanOrEqual(10)
    expect(g.sceneObj.fog, '缺少景深雾').toBeTruthy()
    // 装饰对象不得参与 zoomToFit 包围盒，否则相机会被星云/轨道环拉远
    expect(nebula.__graphObjType).toBe('decor')
    expect(orbit.__graphObjType).toBe('decor')
    // 星系盘在 XZ 平面，初始相机要带俯角，否则只能看到一条线
    const camera = g.calls.cameraPosition.at(0)
    expect(camera?.y).toBeGreaterThan(0)
    // Lambert 线材质需要暖色补光，否则橙色会被青/紫光乘成绿色
    expect(g.calls.lights.at(-1)?.length).toBeGreaterThanOrEqual(4)
    // 节点本身也是星芒 Sprite
    const nodeObj = g._nodeThreeObjectCb?.({ id: 'n1', name: 'Alpha', type: 'concept' })
    expect(nodeObj.children.some((child: any) => child.isSprite)).toBe(true)
    wrapper.unmount()
  })
})

describe('GraphExplorer3D 螺旋星系布局', () => {
  it('节点固定在三臂螺旋盘上，连接线是低透明光纤并带循环扫光粒子', async () => {
    const wrapper = await mountExplorer()
    const g = lastGraph()
    const data = g.calls.graphData.at(-1)
    const nodes = data.nodes as any[]
    expect(nodes.every((n) => typeof n.fx === 'number' && typeof n.fz === 'number')).toBe(true)
    const radii = nodes.map((n) => Math.hypot(n.fx, n.fz))
    expect(new Set(radii.map((r) => r.toFixed(2))).size).toBeGreaterThan(1)
    // 太阳系单元：度数最高的 n2 是恒星，n1/n3 是行星
    const roleById = Object.fromEntries(nodes.map((n) => [n.id, n.orbitalRole]))
    expect(roleById).toEqual({ n1: 'planet', n2: 'sun', n3: 'planet' })
    const sunNode = nodes.find((n) => n.id === 'n2')
    const planetNode = nodes.find((n) => n.id === 'n1')
    const sunObj = g._nodeThreeObjectCb?.(sunNode)
    const planetObj = g._nodeThreeObjectCb?.(planetNode)
    expect(sunObj.children.length).toBeGreaterThan(1)
    expect(planetObj.children.length).toBe(1)
    const sunStar = sunObj.children[0]
    const planetStar = planetObj.children[0]
    expect(sunStar.scale.x).toBeGreaterThan(planetStar.scale.x)
    // 行星要围绕恒星缓慢公转
    expect(planetNode.orbitRadius).toBeGreaterThan(0)
    expect(planetNode.orbitSpeed).toBeGreaterThan(0)
    expect(planetNode.orbitSpeed).toBeLessThan(0.001)
    // 线要细，扫光必须是沿链接方向的长条，不是球/方片
    const fakeLink = { source: 'n1', target: 'n2' }
    const widthAccessor = g.calls.linkWidth.at(-1)
    expect(typeof widthAccessor).toBe('function')
    const linkWidth = widthAccessor(fakeLink)
    expect(linkWidth).toBeLessThan(0.5)
    const particle = g.calls.linkDirectionalParticleThreeObject?.at(-1)?.({})
    expect(particle.geometry.type).toBe('LatheGeometry')
    const stripRadius = particle.geometry.userData?.stripRadius
    // 光带直径只比线径粗一点（1–1.8 倍），且两端靠 Lathe 收细
    expect(stripRadius * 2).toBeGreaterThan(linkWidth)
    expect(stripRadius * 2).toBeLessThan(linkWidth * 2.2)
    expect(particle.material.map).toBeTruthy()
    expect(g.calls.linkDirectionalParticles.at(-1)).toBeGreaterThan(0)
    const speedAccessor = g.calls.linkDirectionalParticleSpeed.at(-1)
    expect(typeof speedAccessor).toBe('function')
    expect(speedAccessor(fakeLink)).toBeGreaterThan(0)
    expect(speedAccessor(fakeLink)).toBeLessThan(0.01)
    const offsetAccessor = g.calls.linkDirectionalParticleOffset.at(-1)
    expect(typeof offsetAccessor).toBe('function')
    expect(offsetAccessor(fakeLink)).toBeGreaterThanOrEqual(0)
    expect(offsetAccessor(fakeLink)).toBeLessThan(1)
    expect(g.calls.linkCurvature.at(-1)).toBeGreaterThanOrEqual(0.35)
    // 光纤不透明度 80%，扫光是密集小白点而非大球
    expect(g.calls.linkOpacity.at(-1)).toBeGreaterThanOrEqual(0.7)
    expect(g.calls.linkDirectionalParticles.at(-1)).toBeGreaterThan(0)
    expect(g.calls.linkDirectionalParticleWidth.at(-1)).toBeLessThanOrEqual(1)
    // 默认不画边；悬停节点后只显示该节点关联边
    const visibility = g.calls.linkVisibility.at(-1)
    expect(typeof visibility).toBe('function')
    expect(visibility({ source: 'n1', target: 'n2' })).toBe(false)
    const visibilityCalls = g.calls.linkVisibility.length
    // 悬停节点放大星芒（不改变图数据/布局）
    g._onNodeHoverCb?.({ id: 'n1' })
    expect(g.calls.linkVisibility.length).toBeGreaterThan(visibilityCalls)
    expect(visibility({ source: 'n1', target: 'n2' })).toBe(true)
    expect(visibility({ source: 'n2', target: 'n3' })).toBe(false)
    const hoveredNeighbourStar = g._nodeThreeObjectCb?.({ id: 'n2', name: 'Beta', type: 'person' }).children[0]
    const hoveredUnrelatedStar = g._nodeThreeObjectCb?.({ id: 'n3', name: 'Gamma', type: 'concept' }).children[0]
    expect(hoveredNeighbourStar.material.opts.opacity).toBeGreaterThan(hoveredUnrelatedStar.material.opts.opacity)
    const hoveredStar = g._nodeThreeObjectCb?.({ id: 'n1', name: 'Alpha', type: 'concept' }).children[0]
    const normalStar = g._nodeThreeObjectCb?.({ id: 'n2', name: 'Beta', type: 'person' }).children[0]
    expect(hoveredStar.scale.x).toBeGreaterThan(normalStar.scale.x)
    // hover 节点的连接线亮金，其他边保持橙色
    expect(g._linkColorCb?.({ source: 'n1', target: 'n2' })).toBe('#ffffffff')
    expect(g._linkColorCb?.({ source: 'n2', target: 'n3' })).toBe('#ff8a00ff')
    // 选中后非关联子图降透明（n1 选中，n2 邻居，n3 无关）
    g._onNodeClickCb?.({ id: 'n1', name: 'Alpha' })
    const selectedStar = g._nodeThreeObjectCb?.({ id: 'n1', name: 'Alpha', type: 'concept' }).children[0]
    const neighbourStar = g._nodeThreeObjectCb?.({ id: 'n2', name: 'Beta', type: 'person' }).children[0]
    const unrelatedStar = g._nodeThreeObjectCb?.({ id: 'n3', name: 'Gamma', type: 'concept' }).children[0]
    expect(selectedStar.material.opts.opacity).toBeGreaterThan(unrelatedStar.material.opts.opacity)
    expect(neighbourStar.material.opts.opacity).toBeGreaterThan(unrelatedStar.material.opts.opacity)
    wrapper.unmount()
  })
})

describe('GraphExplorer3D 光纤配色', () => {
  it('光纤底色为橙色，扫光粒子为白色', async () => {
    const wrapper = await mountExplorer()
    const g = lastGraph()
    const fiberColor = g._linkColorCb?.({ source: 'a', target: 'b' })
    expect(fiberColor).toBe('#ff8a00ff')
    expect(g.calls.linkDirectionalParticleColor.at(-1)).toBe('#ffffff')
    // 关系类型分色：结构=橙、因果=红橙、弱关联=暗橙半透明
    expect(g._linkColorCb?.({ source: 'a', target: 'b', relation: 'part_of' })).toBe('#ff8a00ff')
    expect(g._linkColorCb?.({ source: 'a', target: 'b', relation: 'depends_on' })).toBe('#ffd166ff')
    expect(g._linkColorCb?.({ source: 'a', target: 'b', relation: 'related_to' })).toBe('#ff8a008c')
    // 选中节点后，无关边也必须保持橙色光纤，不再降成近黑色
    g._onNodeClickCb?.({ id: 'n1', name: 'Alpha' })
    const unrelated = g._linkColorCb?.({ source: 'n2', target: 'n3' })
    expect(unrelated).toBe('#ff8a00ff')
    wrapper.unmount()
  })
})

describe('GraphExplorer3D 全节点入视', () => {  beforeEach(() => {
    graphState.instances.length = 0
    vi.clearAllMocks()
  })

  it('数据到位、力导引擎冷却后 zoomToFit 把全部节点框入视口', async () => {
    await mountExplorer()
    const g = lastGraph()
    expect(g).toBeTruthy()
    expect(g.calls.graphData.length).toBeGreaterThan(0)
    expect(g.calls.graphData[0].nodes).toHaveLength(3)
    // 引擎冷却回调触发后才 fit（布局 settled 的包围盒才真实）
    g._onEngineStopCb?.()
    expect(
      g.calls.zoomToFit.length,
      '引擎冷却后必须 zoomToFit，否则固定相机距离裁掉边缘节点（用户症 2）',
    ).toBeGreaterThan(0)
  })

  it('空数据不触发 fit（无节点可框）', async () => {
    await mountExplorer({ nodes: [], edges: [], total_nodes: 0, truncated: false })
    const g = lastGraph()
    g._onEngineStopCb?.()
    expect(g.calls.zoomToFit.length).toBe(0)
  })
})

describe('GraphExplorer3D resize 重测量＋重 fit', () => {
  beforeEach(() => {
    graphState.instances.length = 0
    vi.clearAllMocks()
  })

  it('resize 按容器真实尺寸重设宽高并重新 fit（全屏切换派发的 resize 同路）', async () => {
    const wrapper = await mountExplorer()
    const g = lastGraph()
    stubContainerSize(wrapper, 1200, 900)
    g.calls.width.length = 0
    g.calls.height.length = 0
    g.calls.zoomToFit.length = 0
    window.dispatchEvent(new Event('resize'))
    expect(g.calls.width).toContain(1200)
    expect(g.calls.height).toContain(900)
    expect(
      g.calls.zoomToFit.length,
      'resize 改变视口后必须重新 fit，否则全屏长高的画布仍按旧包围盒裁节点',
    ).toBeGreaterThan(0)
  })
})

describe('GraphExplorer3D 渲染上限单源', () => {
  beforeEach(() => {
    graphState.instances.length = 0
    vi.clearAllMocks()
  })

  it('subgraph 请求不再自带第二份 limit（缺省跟全局设置，由服务端解析）', async () => {
    await mountExplorer()
    expect(requestGet).toHaveBeenCalledWith(
      '/knowledge-graph/agent-1/subgraph',
      { params: { hops: 2 } },
    )
  })
})

describe('GraphExplorer3D 画布空白点击', () => {
  beforeEach(() => {
    graphState.instances.length = 0
    vi.clearAllMocks()
  })

  it('全图态点空白不发请求（此前点空白＝重拉整图，用户实测 bug）', async () => {
    await mountExplorer()
    expect(requestGet).toHaveBeenCalledTimes(1)
    lastGraph()._onBackgroundClickCb?.()
    await flushPromises()
    expect(
      requestGet,
      '全图态没有焦点可退，点空白发第二次请求就是把画布点击变成刷新',
    ).toHaveBeenCalledTimes(1)
  })

  it('聚焦视图点空白真正退回全图：退出请求不带 focus（prop 陈旧曾致退不出去）', async () => {
    await mountExplorer(subgraphFixture, { focusId: 'n2' })
    // 进入请求带 focus（prop 聚焦视图）
    expect(requestGet).toHaveBeenLastCalledWith(
      '/knowledge-graph/agent-1/subgraph',
      { params: { hops: 2, focus: 'n2' } },
    )
    lastGraph()._onBackgroundClickCb?.()
    await flushPromises()
    // 退出请求必须不带 focus：emit('clear') 后父级 prop 同步晚于本次请求，
    // 退出请求若读 props.focusId 会把原聚焦视图原样拉回来（回到全图按钮同一根因）。
    expect(requestGet).toHaveBeenLastCalledWith(
      '/knowledge-graph/agent-1/subgraph',
      { params: { hops: 2 } },
    )
  })

  it('全图态点节点再点空白：清高亮并通知父级，但不发请求', async () => {
    const wrapper = await mountExplorer()
    const g = lastGraph()
    g._onNodeClickCb?.({ id: 'n1', name: 'Alpha' })
    g._onBackgroundClickCb?.()
    await flushPromises()
    expect(wrapper.emitted('clear')).toBeTruthy()
    expect(
      requestGet,
      '取消高亮不是换数据：清选中不得触发 refetch',
    ).toHaveBeenCalledTimes(1)
  })
})