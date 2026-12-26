/**
 * 前端应用启动入口
 * - 职责：创建 Vue 应用实例，注册 Pinia 状态管理、Vue Router 路由、Element Plus 中文组件库及全量图标组件，并挂载根组件。
 * - 上下游依赖：挂载 `App.vue`，引入 `router/index.ts` 与全局样式 `styles/main.css`。
 */
import { createApp } from 'vue'
import { createPinia } from 'pinia'
import ElementPlus from 'element-plus'
import zhCn from 'element-plus/es/locale/lang/zh-cn'
import 'element-plus/dist/index.css'
import * as ElementPlusIconsVue from '@element-plus/icons-vue'

import App from './App.vue'
import router from './router'
import './styles/main.css'

// 创建并装配 Vue 应用插件
const app = createApp(App)
app.use(createPinia())
app.use(router)
app.use(ElementPlus, { locale: zhCn })

// 全局注册 Element Plus 图标，便于在导航、按钮与状态标签中按名引用
for (const [key, component] of Object.entries(ElementPlusIconsVue)) {
  app.component(key, component)
}

app.mount('#app')
