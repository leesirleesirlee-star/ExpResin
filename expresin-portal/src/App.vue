<script setup>
import { computed, watch } from 'vue'
import { useRoute } from 'vue-router'
import AppHeader from './components/AppHeader.vue'
import FloatingVoiceOrb from './components/voice/FloatingVoiceOrb.vue'
import { useToast } from './composables/useToast.js'
import { navDirection } from './router/index.js'
import { close as closeVoiceRuntime } from './data/voiceRuntime.js'

const { toasts, dismiss } = useToast()
const route = useRoute()

/* 语音球只悬浮在实验流程的四个主页面上，/jarvis 有自己的全屏球。 */
const orbRoutes = ['home', 'setup', 'recognize', 'archive']
const showFloatingOrb = computed(() => orbRoutes.includes(String(route.name || '')))

/* 语音会话跨页面存活，但只应该活在「有语音入口」的页面里：
   离开这些页面（如管理后台、登录页）时立刻关闭，麦克风不会在后台一直采集。 */
const voiceRoutes = [...orbRoutes, 'jarvis']
watch(
  () => route.name,
  (name) => {
    if (!voiceRoutes.includes(String(name || ''))) closeVoiceRuntime()
  },
)

/* bare 路由（欢迎页 / 登录页）：无顶栏的全屏页，App.vue 网格也要让出顶栏行 */
const bare = computed(() => Boolean(route.meta.bare))

/* Chat 工作台的路由层只做短交叉淡化，三栏的「两侧进入 + 底层缩放」由
   WorkbenchLayout 同步负责，避免旧的整页横移与栏级动画叠加。
   其余页面仍按功能导航的空间顺序前进/后退，同级或未知方向纯淡入淡出。 */
const transitionName = computed(() => {
  if (route.meta.chatWorkbench) return 'page-workbench'
  if (navDirection.value === 'forward') return 'page-right'
  if (navDirection.value === 'back') return 'page-left'
  if (navDirection.value === 'none') return 'page-none'
  return 'page-fade'
})
</script>

<template>
  <div class="app" :class="{ 'app--bare': bare }">
    <AppHeader v-if="!bare" />
    <router-view v-slot="{ Component, route }">
      <!-- 默认模式（新旧页同时过渡）：新页挂载不依赖旧页 afterLeave，
           避免 out-in 在含 Teleport/Modal 的页面上交换子节点时死锁导致整页空白。
           过渡类落在 .page-stage 包装层而非视图根元素：视图 scoped 样式
           （如 .page { position: relative }）曾覆盖 leave-active 的 absolute
           定位，旧页滞留文档流把新页挤到网格外，旧页移除时新页突然上跳；
           包装层样式由全局 base.css 控制，视图无法意外覆盖。 -->
      <Transition :name="transitionName">
        <div :key="route.path" class="page-stage">
          <component :is="Component" />
        </div>
      </Transition>
    </router-view>

    <FloatingVoiceOrb v-if="showFloatingOrb" />

    <Teleport to="body">
      <div class="locale-veil" aria-hidden="true"></div>
    </Teleport>

    <TransitionGroup name="toast" tag="div" class="toast-stack">
      <div
        v-for="t in toasts"
        :key="t.id"
        class="toast"
        :class="`toast--${t.tone}`"
        :role="t.tone === 'error' ? 'alert' : 'status'"
      >
        <span class="toast-dot" aria-hidden="true"></span>
        <p class="toast-text">{{ t.text }}</p>
        <button class="toast-close" type="button" :aria-label="$t('关闭提示')" @click="dismiss(t.id)">
          ×
        </button>
      </div>
    </TransitionGroup>
  </div>
</template>

<style scoped>
.app {
  position: relative;
  display: grid;
  grid-template-rows: var(--topbar-h) minmax(0, 1fr);
  height: 100%;
  background: var(--bg-canvas);
  overflow: hidden;
}

/* bare 页（欢迎/登录）无顶栏，网格让出第一行 */
.app--bare {
  grid-template-rows: minmax(0, 1fr);
}

/* 5.1 允许的微妙径向渐变，透明度 ≤ 0.1 */
.app::before {
  content: '';
  position: absolute;
  inset: 0;
  pointer-events: none;
  background:
    radial-gradient(60% 50% at 15% 0%, var(--ambient-warm), transparent 70%),
    radial-gradient(50% 40% at 100% 100%, var(--ambient-cool), transparent 70%);
  opacity: 0.5;
  z-index: 0;
}

.toast-stack {
  position: absolute;
  right: var(--space-5);
  bottom: var(--space-5);
  display: flex;
  flex-direction: column;
  gap: var(--space-2);
  width: 340px;
  max-width: calc(100vw - var(--space-5) * 2);
  z-index: var(--z-toast);
}

.toast {
  display: flex;
  align-items: flex-start;
  gap: var(--space-3);
  padding: var(--space-3) var(--space-4);
  border: 1px solid var(--border-subtle);
  border-left: 3px solid var(--border-strong);
  border-radius: var(--radius-lg);
  background: var(--bg-secondary);
  box-shadow: var(--shadow-lg);
  font: var(--text-sm);
}
.toast-dot {
  flex: none;
  width: 6px;
  height: 6px;
  margin-top: 6px;
  border-radius: var(--radius-full);
  background: var(--text-tertiary);
}
.toast-text {
  flex: 1;
  min-width: 0;
  margin: 0;
  line-height: 1.45;
  word-break: break-word;
}
.toast-close {
  flex: none;
  width: 24px;
  height: 24px;
  margin: -2px -4px 0 0;
  border: none;
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--text-tertiary);
  font-size: 18px;
  line-height: 1;
  cursor: pointer;
}
.toast-close:hover {
  background: var(--bg-tertiary);
  color: var(--text-primary);
}

.toast--success {
  border-left-color: var(--success);
}
.toast--success .toast-dot {
  background: var(--success);
}
.toast--warning {
  border-left-color: var(--warning);
}
.toast--warning .toast-dot {
  background: var(--warning);
}
.toast--error {
  border-left-color: var(--error);
}
.toast--error .toast-dot {
  background: var(--error);
}
.toast--info .toast-dot {
  background: var(--info);
}

.toast-enter-active {
  transition: all var(--duration-normal) var(--ease-decelerate);
}
.toast-leave-active {
  transition: all var(--duration-fast) var(--ease-accelerate);
}
.toast-enter-from,
.toast-leave-to {
  opacity: 0;
  transform: translateX(16px);
}

@media (max-width: 480px) {
  .app:not(.app--bare) {
    grid-template-rows: var(--topbar-h-mobile) minmax(0, 1fr);
  }
  .toast-stack {
    right: var(--space-4);
    left: var(--space-4);
    width: auto;
  }
}
</style>
