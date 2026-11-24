import { createRouter, createWebHashHistory } from 'vue-router'
import { ref } from 'vue'
import { auth, isAdmin, isLoggedIn } from '../data/auth.js'

/**
 * 页面分工（避免单页堆叠全部功能）：
 *   /welcome       初始欢迎页（未登录入口；bare：无顶栏）
 *   /auth          登录 / 注册 / 修改密码（bare）
 *   /              工作台首页：概览、待办、快捷入口
 *   /jarvis        Jarvis 语音助手：Siri 球体与全屏实时字幕
 *   /setup         实验前：Jarvis 引导 + 初始实验信息
 *   /recognize     实验后：上传 → 识别 → 逐列确认
 *   /archive       实验档案：规范文档检索与调用
 *   /archive/:id   规范文档详情
 *   /admin         管理员：用户与全部实验数据（requiresAdmin）
 *   /api-docs      API 文档（规范第九章）
 *
 * meta 约定：public 免登录；bare 无顶栏全屏；requiresAuth 默认均需登录；
 * requiresAdmin 仅管理员。
 */
/* 动态 import 只在这里定义一次：路由、悬停预取和空闲预热共用同一个
   module promise，浏览器不会为同一 chunk 发出重复请求。 */
const loadWelcome = () => import('../views/WelcomeView.vue')
const loadAuth = () => import('../views/AuthView.vue')
const loadHome = () => import('../views/HomeView.vue')
const loadVoiceLab = () => import('../views/VoiceLabView.vue')
const loadSetup = () => import('../views/SetupView.vue')
const loadRecognize = () => import('../views/RecognizeView.vue')
const loadArchive = () => import('../views/ArchiveView.vue')
const loadArchiveDetail = () => import('../views/ArchiveDetailView.vue')
const loadAdmin = () => import('../views/AdminView.vue')
const loadApiDocs = () => import('../views/ApiDocsView.vue')

const routes = [
  {
    path: '/welcome',
    name: 'welcome',
    component: loadWelcome,
    meta: { public: true, bare: true },
  },
  {
    path: '/auth',
    name: 'auth',
    component: loadAuth,
    meta: { public: true, bare: true },
  },
  {
    path: '/',
    name: 'home',
    component: loadHome,
    meta: { requiresAuth: true },
  },
  {
    path: '/jarvis',
    name: 'jarvis',
    component: loadVoiceLab,
    meta: { requiresAuth: true },
  },
  { path: '/workbench', redirect: '/' },
  { path: '/voice-lab', redirect: '/jarvis' },
  {
    path: '/setup',
    name: 'setup',
    component: loadSetup,
    meta: { requiresAuth: true, chatWorkbench: true },
  },
  {
    path: '/recognize',
    name: 'recognize',
    component: loadRecognize,
    meta: { requiresAuth: true, chatWorkbench: true },
  },
  {
    path: '/archive',
    name: 'archive',
    component: loadArchive,
    meta: { requiresAuth: true },
  },
  {
    path: '/archive/:id',
    name: 'archive-detail',
    component: loadArchiveDetail,
    meta: { requiresAuth: true },
  },
  {
    path: '/admin',
    name: 'admin',
    component: loadAdmin,
    meta: { requiresAuth: true, requiresAdmin: true },
  },
  {
    path: '/api-docs',
    name: 'api-docs',
    component: loadApiDocs,
    meta: { requiresAuth: true },
  },
  { path: '/:pathMatch(.*)*', redirect: '/' },
]

const VIEW_LOADERS = {
  '/welcome': loadWelcome,
  '/auth': loadAuth,
  '/': loadHome,
  '/jarvis': loadVoiceLab,
  '/setup': loadSetup,
  '/recognize': loadRecognize,
  '/archive': loadArchive,
  '/archive/:id': loadArchiveDetail,
  '/admin': loadAdmin,
  '/api-docs': loadApiDocs,
}

/** 指针/键盘指向导航时只预取用户真正要去的 chunk。 */
export function prefetchRoute(path) {
  const loader = VIEW_LOADERS[path]
  if (!loader) return
  loader().catch(() => {
    /* 预取失败不阻塞导航，真正点击时会重新请求并展示路由错误 */
  })
}

/**
 * 空闲时只预热主流程，而不是把所有页面（含登录、管理、API 文档）一次性拉完。
 * 弱网/省流量模式直接跳过；主流程仍可在首屏可交互后快速切换。
 */
export function prefetchViewChunks() {
  const connection = typeof navigator !== 'undefined' ? navigator.connection : null
  if (connection?.saveData || /(^|-)2g$/.test(connection?.effectiveType || '')) return
  for (const path of ['/', '/setup', '/recognize', '/archive']) prefetchRoute(path)
}

const router = createRouter({
  history: createWebHashHistory(),
  routes,
  scrollBehavior: () => ({ top: 0 }),
})

/* ---- 顶栏切换方向 → 页面过渡方向 ----
   顶栏四项有固定空间顺序，页面滑动方向与导航方向一致才有「动画链接」：
   向右走（索引增大）新页从右滑入、旧页向左滑出；向左走反之。
   详情页 / API 文档视为更深层级（始终在「右」侧）。
   bare 页（欢迎/登录）不参与空间序列，统一淡入淡出。 */
const NAV_ORDER = ['/', '/jarvis', '/setup', '/recognize', '/archive']

/* 向导步骤组：/setup 与 /recognize 共用同一条「录入 → 识别 → 归档」步骤条，
   且两页静止位置完全一致（WorkbenchLayout 三列等宽栅格居中）。
   组内互切若沿用方向性滑动，步骤条会随页面横移 ±24px，
   被用户读成「步骤条位置不同、在动」——组内改用零位移过渡（page-none），
   步骤条原地固定，仅激活步骤在原地推进。 */
const navIndex = (path) => {
  const i = NAV_ORDER.indexOf(path)
  return i === -1 ? NAV_ORDER.length : i
}
/** @type {import('vue').Ref<'forward'|'back'|'fade'|'none'>} */
export const navDirection = ref('fade')

const WIZARD_STEPS = ['/setup', '/recognize']

router.beforeEach((to, from) => {
  /* 过渡方向（原导航动画逻辑） */
  if (WIZARD_STEPS.includes(to.path) && WIZARD_STEPS.includes(from.path)) {
    /* 步骤向导组内互切：纯淡入淡出，步骤条固定不动 */
    navDirection.value = 'none'
  } else if (to.meta.bare || from.meta.bare) {
    navDirection.value = 'fade'
  } else {
    const ti = navIndex(to.path)
    const fi = navIndex(from.path)
    navDirection.value = ti === fi ? 'fade' : ti > fi ? 'forward' : 'back'
  }

  /* 鉴权守卫（auth_v1）。main.js 在挂载前 await initAuth()，
     此处读取的登录态必是已校验后的结果。 */
  if (to.meta.public) {
    // 已登录用户回到欢迎页没有意义，直接进语音台。
    if (to.name === 'welcome' && isLoggedIn.value) return { name: 'jarvis' }
    return true
  }
  if (!isLoggedIn.value) {
    return {
      name: 'welcome',
      query: to.fullPath === '/' ? {} : { redirect: to.fullPath },
    }
  }
  // 种子 admin 等带强制改密标记的账号：改完密码前哪也去不了
  if (auth.user?.must_change_password && to.name !== 'auth') {
    return { name: 'auth', query: { mode: 'change' } }
  }
  if (to.meta.requiresAdmin && !isAdmin.value) return { name: 'home' }
  return true
})

export default router
