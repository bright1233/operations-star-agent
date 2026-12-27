import { createRouter, createWebHistory } from 'vue-router'
import LoginView from './views/LoginView.vue'
import DashboardView from './views/DashboardView.vue'

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/login', name: '登录', component: LoginView, meta: { public: true } },
    { path: '/', redirect: '/dashboard' },
    { path: '/dashboard', name: '运营总览', component: DashboardView },
    { path: '/accounts', name: '账号管理', component: () => import('./views/AccountsView.vue') },
    { path: '/browser-profiles', name: '浏览器环境', component: () => import('./views/BrowserProfilesView.vue') },
    { path: '/settings', name: '系统设置与风控', component: () => import('./views/SystemSettingsView.vue') },
    { path: '/tasks', name: '任务自动执行中心', component: () => import('./views/TasksView.vue') },
    { path: '/contents', name: '内容与素材', component: () => import('./views/ContentsView.vue') },
    { path: '/analysis', name: '数据可视化', component: () => import('./views/AnalysisView.vue') },
    { path: '/competitors', name: '竞品分析', component: () => import('./views/CompetitorAnalysisView.vue') },
    { path: '/reports', redirect: '/analysis' },
    { path: '/users', name: '用户管理', component: () => import('./views/UsersView.vue') },
    { path: '/agent', name: '智能体工作台', component: () => import('./views/AgentWorkbenchView.vue') },
  ],
})

router.beforeEach((to) => {
  if (!to.meta.public && !localStorage.getItem('x_agent_ops_token')) return '/login'
  if (to.path === '/login' && localStorage.getItem('x_agent_ops_token')) return '/dashboard'
})

export default router
