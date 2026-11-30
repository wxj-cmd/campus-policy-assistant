<template>
  <div class="admin-layout">
    <!-- 侧栏 -->
    <aside class="admin-sidebar">
      <div class="side-brand"><BrandMark /></div>
      <div class="side-label">管理后台</div>
      <nav>
        <button v-for="item in navItems" :key="item.key" class="nav-item" :class="{ active: activeTab === item.key }" @click="activeTab = item.key">
          <component :is="item.icon" :size="17" /> {{ item.label }}
        </button>
      </nav>
      <div class="side-foot">
        <router-link to="/chat" class="nav-item"><ArrowLeft :size="17" /> 返回问答</router-link>
      </div>
    </aside>

    <!-- 内容 -->
    <main class="admin-main">
      <header class="admin-topbar">
        <div>
          <h1>{{ currentNav.label }}</h1>
          <p>{{ currentNav.desc }}</p>
        </div>
        <div class="topbar-right">
          <RoleTag :role="auth.role" />
          <button class="btn-ghost" @click="logout"><LogOut :size="15" /> 退出</button>
        </div>
      </header>

      <div class="admin-content">
        <!-- 概览 -->
        <section v-if="activeTab === 'overview'">
          <div class="stat-grid">
            <div class="stat-card"><div class="stat-icon primary"><Users :size="20" /></div><div><div class="stat-value">{{ overview.users || '—' }}</div><div class="stat-label">用户总数</div></div></div>
            <div class="stat-card"><div class="stat-icon sky"><MessageSquare :size="20" /></div><div><div class="stat-value">{{ overview.todayChats ?? '—' }}</div><div class="stat-label">今日问答</div></div></div>
            <div class="stat-card"><div class="stat-icon green"><FileText :size="20" /></div><div><div class="stat-value">{{ overview.documents ?? '—' }}</div><div class="stat-label">知识库文档</div></div></div>
            <div class="stat-card"><div class="stat-icon warn"><Headset :size="20" /></div><div><div class="stat-value">{{ overview.pendingEscalations ?? '—' }}</div><div class="stat-label">待处理工单</div></div></div>
          </div>
          <div class="panel">
            <div class="panel-head"><h3>角色分布</h3></div>
            <div class="panel-body">
              <div v-for="r in overview.roleDistribution || []" :key="r.role" class="dist-row">
                <span class="dist-name">{{ roleLabel(r.role) }}</span>
                <div class="dist-bar"><i :style="{ width: distPercent(r.count) + '%' }"></i></div>
                <span class="dist-count">{{ r.count }}</span>
              </div>
              <EmptyState v-if="!(overview.roleDistribution || []).length" title="暂无统计数据" description="有用户注册后即可查看" />
            </div>
          </div>
        </section>

        <!-- 用户管理 -->
        <section v-else-if="activeTab === 'users'">
          <div class="toolbar">
            <div class="search-box"><Search :size="15" /><input v-model="userKeyword" placeholder="搜索用户名 / 姓名 / 学院" @input="debouncedUsers" /></div>
            <select v-model="userRoleFilter" class="filter-select" @change="loadUsers"><option value="">全部角色</option><option value="student">学生</option><option value="teacher">教师</option><option value="admin">管理员</option></select>
            <select v-model="userStatusFilter" class="filter-select" @change="loadUsers"><option value="">全部状态</option><option value="active">正常</option><option value="disabled">已禁用</option></select>
          </div>
          <div class="panel">
            <div class="table-wrap">
              <table class="data-table">
                <thead><tr><th>ID</th><th>学号/工号</th><th>姓名</th><th>学院/部门</th><th>角色</th><th>状态</th><th>注册时间</th><th>操作</th></tr></thead>
                <tbody>
                  <tr v-for="u in users" :key="u.id">
                    <td class="muted">{{ u.id }}</td><td>{{ u.username }}</td><td>{{ u.display_name }}</td><td class="muted">{{ u.college }}</td>
                    <td><RoleTag :role="u.role" /></td>
                    <td><span class="status-dot" :class="u.status"></span>{{ u.status === 'active' ? '正常' : '禁用' }}</td>
                    <td class="muted">{{ u.created_at }}</td>
                    <td>
                      <button class="link-btn" @click="viewConversations(u.username)">对话</button>
                      <button v-if="u.role !== 'super_admin'" class="link-btn" @click="toggleStatus(u)">{{ u.status === 'active' ? '禁用' : '启用' }}</button>
                      <button v-if="auth.isSuperAdmin && u.role !== 'super_admin'" class="link-btn primary" @click="openRoleDialog(u)">改角色</button>
                    </td>
                  </tr>
                  <tr v-if="!users.length"><td colspan="8" class="empty-cell">暂无用户数据</td></tr>
                </tbody>
              </table>
            </div>
            <div class="pagination">
              <span>共 {{ userTotal }} 条</span>
              <button :disabled="userPage <= 1" @click="userPage--; loadUsers()">上一页</button>
              <span>{{ userPage }}</span>
              <button :disabled="userPage * 20 >= userTotal" @click="userPage++; loadUsers()">下一页</button>
            </div>
          </div>
        </section>

        <!-- 对话审计 -->
        <section v-else-if="activeTab === 'logs'">
          <div class="toolbar">
            <select v-model="logActionFilter" class="filter-select" @change="loadLogs"><option value="">全部操作</option><option v-for="(label, key) in actionMap" :key="key" :value="key">{{ label }}</option></select>
            <div class="search-box"><Search :size="15" /><input v-model="logUsernameFilter" placeholder="用户名" @input="debouncedLogs" /></div>
          </div>
          <div class="panel">
            <div class="table-wrap">
              <table class="data-table">
                <thead><tr><th>ID</th><th>用户</th><th>操作</th><th>详情</th><th>IP</th><th>时间</th></tr></thead>
                <tbody>
                  <tr v-for="log in logs" :key="log.id">
                    <td class="muted">{{ log.id }}</td><td>{{ log.username || '—' }}</td>
                    <td><span class="action-tag">{{ actionMap[log.action] || log.action }}</span></td>
                    <td class="detail-cell"><code>{{ formatDetail(log.detail) }}</code></td>
                    <td class="muted">{{ log.ip_address }}</td><td class="muted">{{ log.created_at }}</td>
                  </tr>
                  <tr v-if="!logs.length"><td colspan="6" class="empty-cell">暂无日志</td></tr>
                </tbody>
              </table>
            </div>
            <div class="pagination">
              <span>共 {{ logTotal }} 条</span>
              <button :disabled="logPage <= 1" @click="logPage--; loadLogs()">上一页</button>
              <span>{{ logPage }}</span>
              <button :disabled="logPage * 20 >= logTotal" @click="logPage++; loadLogs()">下一页</button>
            </div>
          </div>
        </section>

        <!-- 对话查看 -->
        <section v-else-if="activeTab === 'conversations'">
          <div class="panel">
            <div class="panel-body">
              <div class="conv-search"><Search :size="16" /><input v-model="convUsername" placeholder="输入用户名查看其对话" @keydown.enter="searchConversations" /><button class="btn-primary" @click="searchConversations">查询</button></div>
              <div v-if="convList.length" class="conv-results">
                <div v-for="c in convList" :key="c.id" class="conv-row" @click="openConversation(c)">
                  <MessageSquare :size="16" /><span class="truncate">{{ c.title }}</span><span class="muted">{{ c.created_at }}</span><ChevronRight :size="15" />
                </div>
              </div>
              <EmptyState v-else-if="searched" title="未找到对话" description="请确认用户名是否正确" />
            </div>
          </div>
        </section>

        <!-- 文档与缓存 -->
        <section v-else-if="activeTab === 'documents'">
          <div class="panel">
            <div class="panel-head"><h3>知识库与缓存管理</h3></div>
            <div class="panel-body">
              <div class="info-row"><span>知识库文档数</span><strong>{{ overview.documents ?? '—' }}</strong></div>
              <div class="info-row"><span>向量索引</span><strong>已构建</strong></div>
              <div class="info-row"><span>回答缓存 / 检索缓存</span><strong>运行中</strong></div>
              <div class="cache-actions">
                <button class="btn-primary" @click="clearCache"><Trash2 :size="15" /> 清空缓存</button>
                <span class="hint">知识库更新后请清空缓存，避免返回旧答案</span>
              </div>
              <div class="rebuild-tip"><Info :size="15" /> 重建索引请在服务器执行：<code>python backend/init_knowledge.py</code></div>
            </div>
          </div>
        </section>

        <!-- 工单 -->
        <section v-else-if="activeTab === 'escalations'">
          <div class="panel">
            <div class="panel-head"><h3>转人工工单</h3><span class="muted">{{ escalations.length }} 条</span></div>
            <div class="panel-body">
              <div v-for="e in escalations" :key="e.id" class="escalation-card">
                <div class="esc-head"><strong>#{{ e.id }} · {{ e.username || '未知用户' }}</strong><span class="status-dot" :class="e.status === 'resolved' ? 'active' : 'disabled'">{{ e.status === 'resolved' ? '已处理' : '待处理' }}</span></div>
                <p class="esc-content">{{ e.question || e.detail || '（无问题内容）' }}</p>
                <div class="esc-foot"><span class="muted">{{ e.created_at }}</span><button v-if="e.status !== 'resolved'" class="link-btn primary" @click="resolveTicket(e)">标记已处理</button></div>
              </div>
              <EmptyState v-if="!escalations.length" title="暂无工单" description="用户提交转人工申请后会显示在这里" />
            </div>
          </div>
        </section>
      </div>
    </main>

    <!-- 角色弹窗 -->
    <Teleport to="body">
      <div v-if="roleDialog.visible" class="modal-mask" @click.self="roleDialog.visible = false">
        <div class="modal">
          <h3>修改用户角色</h3>
          <p>将 <strong>{{ roleDialog.user?.display_name }}</strong> 的角色改为：</p>
          <select v-model="roleDialog.role" class="filter-select wide"><option value="student">学生</option><option value="teacher">教师</option><option value="admin">管理员</option></select>
          <div class="modal-actions"><button class="btn-ghost" @click="roleDialog.visible = false">取消</button><button class="btn-primary" @click="saveRole">保存</button></div>
        </div>
      </div>
    </Teleport>
  </div>
</template>

<script setup>
import { ref, computed, onMounted, watch } from 'vue'
import { useRouter } from 'vue-router'
import {
  LayoutDashboard, Users, ScrollText, MessagesSquare, FileText, Headset, ArrowLeft, LogOut,
  Search, ChevronRight, Trash2, Info,
} from 'lucide-vue-next'
import BrandMark from '@/components/BrandMark.vue'
import RoleTag from '@/components/RoleTag.vue'
import EmptyState from '@/components/EmptyState.vue'
import { useAuthStore } from '@/stores/auth'
import { adminApi } from '@/api'
import { confirm } from '@/utils/confirm'
import { success, error } from '@/utils/toast'

const router = useRouter()
const auth = useAuthStore()
const activeTab = ref('overview')
const navItems = [
  { key: 'overview', label: '数据概览', desc: '系统使用情况一览', icon: LayoutDashboard },
  { key: 'users', label: '用户管理', desc: '管理账号、角色与状态', icon: Users },
  { key: 'logs', label: '审计日志', desc: '查看操作与安全审计记录', icon: ScrollText },
  { key: 'conversations', label: '对话查看', desc: '按用户查询历史对话', icon: MessagesSquare },
  { key: 'documents', label: '文档与缓存', desc: '知识库状态与缓存管理', icon: FileText },
  { key: 'escalations', label: '转人工工单', desc: '处理用户的人工协助请求', icon: Headset },
]
const currentNav = computed(() => navItems.find((n) => n.key === activeTab.value) || navItems[0])

const overview = ref({})
const users = ref([])
const userTotal = ref(0)
const userPage = ref(1)
const userKeyword = ref('')
const userRoleFilter = ref('')
const userStatusFilter = ref('')
const logs = ref([])
const logTotal = ref(0)
const logPage = ref(1)
const logActionFilter = ref('')
const logUsernameFilter = ref('')
const convUsername = ref('')
const convList = ref([])
const searched = ref(false)
const escalations = ref([])
const roleDialog = ref({ visible: false, user: null, role: 'student' })

const actionMap = {
  login: '登录', register: '注册', logout: '退出', chat: '问答', chat_blocked: '内容拦截',
  answer_generated: '生成回答', delete_conversation: '删除对话', create_conversation: '新建对话',
  escalation: '转人工', admin_action: '管理操作', token_refresh: '刷新令牌',
}

function roleLabel(role) { return ({ student: '学生', teacher: '教师', admin: '管理员', super_admin: '超级管理员' })[role] || role }
function distPercent(count) { const total = (overview.value.roleDistribution || []).reduce((s, r) => s + r.count, 0); return total ? Math.round(count / total * 100) : 0 }
function formatDetail(detail) { try { return typeof detail === 'string' ? JSON.stringify(JSON.parse(detail)) : JSON.stringify(detail) } catch { return String(detail || '') } }

async function loadOverview() {
  try { overview.value = (await adminApi.overview()).data } catch { overview.value = {} }
}
async function loadUsers() {
  try {
    const res = await adminApi.listUsers({ page: userPage.value, page_size: 20, keyword: userKeyword.value, role: userRoleFilter.value, status: userStatusFilter.value })
    users.value = res.data.items || []
    userTotal.value = res.data.total || 0
  } catch { error('加载用户列表失败') }
}
async function loadLogs() {
  try {
    const res = await adminApi.getLogs({ page: logPage.value, page_size: 20, action: logActionFilter.value, username: logUsernameFilter.value })
    logs.value = res.data.items || []
    logTotal.value = res.data.total || 0
  } catch { error('加载日志失败') }
}
async function loadEscalations() {
  try { escalations.value = (await adminApi.listEscalations()).data.items || [] } catch { escalations.value = [] }
}
let userTimer, logTimer
function debouncedUsers() { clearTimeout(userTimer); userTimer = setTimeout(() => { userPage.value = 1; loadUsers() }, 300) }
function debouncedLogs() { clearTimeout(logTimer); logTimer = setTimeout(() => { logPage.value = 1; loadLogs() }, 300) }

async function toggleStatus(u) {
  const next = u.status === 'active' ? 'disabled' : 'active'
  const ok = await confirm({ title: next === 'disabled' ? '禁用账号' : '启用账号', message: `确定要${next === 'disabled' ? '禁用' : '启用'}「${u.display_name}」吗？`, confirmText: '确定', type: next === 'disabled' ? 'danger' : 'warning' })
  if (!ok) return
  try { await adminApi.updateUserStatus(u.id, next); success('操作成功'); loadUsers() } catch { error('操作失败') }
}
function openRoleDialog(u) { roleDialog.value = { visible: true, user: u, role: u.role } }
async function saveRole() {
  try { await adminApi.updateUserRole(roleDialog.value.user.id, roleDialog.value.role); success('角色已更新'); roleDialog.value.visible = false; loadUsers() } catch { error('更新失败') }
}
async function searchConversations() {
  if (!convUsername.value.trim()) return error('请输入用户名')
  try {
    const res = await adminApi.getUserConversations(convUsername.value.trim())
    convList.value = res.data.conversations || []
    searched.value = true
  } catch { error('查询失败，请确认用户名') }
}
function openConversation(c) { router.push({ path: '/chat', query: { conv: c.id } }) }
async function clearCache() {
  const ok = await confirm({ title: '清空缓存', message: '清空后用户下次提问将重新检索，确定继续吗？' })
  if (!ok) return
  try { await adminApi.clearCache(); success('缓存已清空') } catch { error('清空失败') }
}
async function resolveTicket(e) {
  try { await adminApi.resolveEscalation(e.id, { status: 'resolved' }); success('已标记为处理完成'); loadEscalations() } catch { error('操作失败') }
}
function logout() { auth.logout(); router.push('/login') }

function loadCurrent() {
  if (activeTab.value === 'overview') loadOverview()
  else if (activeTab.value === 'users') loadUsers()
  else if (activeTab.value === 'logs') loadLogs()
  else if (activeTab.value === 'escalations') loadEscalations()
}
watch(activeTab, loadCurrent)
onMounted(() => { loadOverview() })
</script>

<style scoped>
.admin-layout { display: flex; height: 100vh; background: var(--color-bg); }
.admin-sidebar { width: 220px; flex-shrink: 0; background: var(--color-surface); border-right: 1px solid var(--color-border); display: flex; flex-direction: column; }
.side-brand { padding: var(--space-5) var(--space-4); border-bottom: 1px solid var(--color-divider); }
.side-label { padding: var(--space-4) var(--space-4) var(--space-2); font-size: var(--text-xs); color: var(--color-text-tertiary); }
.admin-sidebar nav { padding: 0 var(--space-2); flex: 1; }
.nav-item { display: flex; align-items: center; gap: 9px; width: 100%; padding: 10px var(--space-3); border-radius: var(--radius-sm); font-size: var(--text-sm); color: var(--color-text-secondary); text-align: left; }
.nav-item:hover { background: var(--color-surface-muted); color: var(--color-text); text-decoration: none; }
.nav-item.active { background: var(--color-primary-50); color: var(--color-primary); font-weight: 500; }
.side-foot { padding: var(--space-3) var(--space-2); border-top: 1px solid var(--color-divider); }
.admin-main { flex: 1; min-width: 0; display: flex; flex-direction: column; }
.admin-topbar { height: 76px; flex-shrink: 0; display: flex; align-items: center; justify-content: space-between; padding: 0 var(--space-8); background: var(--color-surface); border-bottom: 1px solid var(--color-border); }
.admin-topbar h1 { font-size: var(--text-lg); margin: 0 0 2px; color: var(--color-brand-deep); }
.admin-topbar p { font-size: var(--text-xs); color: var(--color-text-tertiary); margin: 0; }
.topbar-right { display: flex; align-items: center; gap: var(--space-3); }
.btn-ghost { display: flex; align-items: center; gap: 6px; padding: 7px 12px; border: 1px solid var(--color-border); border-radius: var(--radius-sm); color: var(--color-text-secondary); font-size: var(--text-sm); }
.btn-ghost:hover { background: var(--color-surface-muted); }
.admin-content { flex: 1; overflow-y: auto; padding: var(--space-6) var(--space-8); }

.stat-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: var(--space-4); margin-bottom: var(--space-5); }
.stat-card { display: flex; align-items: center; gap: var(--space-4); padding: var(--space-5); background: var(--color-surface); border: 1px solid var(--color-border); border-radius: var(--radius-md); }
.stat-icon { width: 44px; height: 44px; border-radius: var(--radius-md); display: flex; align-items: center; justify-content: center; }
.stat-icon.primary { background: var(--color-primary-50); color: var(--color-primary); }
.stat-icon.sky { background: #E5F6FD; color: var(--color-brand-sky); }
.stat-icon.green { background: var(--color-success-bg); color: var(--color-success); }
.stat-icon.warn { background: var(--color-warning-bg); color: var(--color-warning); }
.stat-value { font-size: var(--text-2xl); font-weight: 600; color: var(--color-brand-deep); line-height: 1.2; }
.stat-label { font-size: var(--text-xs); color: var(--color-text-secondary); margin-top: 4px; }

.panel { background: var(--color-surface); border: 1px solid var(--color-border); border-radius: var(--radius-md); overflow: hidden; margin-bottom: var(--space-5); }
.panel-head { display: flex; align-items: center; justify-content: space-between; padding: var(--space-4) var(--space-5); border-bottom: 1px solid var(--color-divider); }
.panel-head h3 { font-size: var(--text-md); margin: 0; font-weight: 500; }
.panel-body { padding: var(--space-5); }
.toolbar { display: flex; gap: var(--space-3); margin-bottom: var(--space-4); }
.search-box { display: flex; align-items: center; gap: 7px; padding: 0 11px; height: 36px; border: 1px solid var(--color-border); border-radius: var(--radius-sm); background: var(--color-surface); color: var(--color-text-tertiary); }
.search-box:focus-within { border-color: var(--color-primary); }
.search-box input { border: none; outline: none; background: transparent; font-size: var(--text-sm); width: 240px; }
.filter-select { height: 36px; padding: 0 12px; border: 1px solid var(--color-border); border-radius: var(--radius-sm); background: var(--color-surface); font-size: var(--text-sm); color: var(--color-text-secondary); }
.filter-select.wide { width: 100%; margin: var(--space-3) 0; }

.table-wrap { overflow-x: auto; }
.data-table { width: 100%; border-collapse: collapse; font-size: var(--text-sm); }
.data-table th { padding: 11px var(--space-3); text-align: left; font-weight: 500; color: var(--color-text-secondary); background: var(--color-surface-muted); border-bottom: 1px solid var(--color-border); white-space: nowrap; }
.data-table td { padding: 11px var(--space-3); border-bottom: 1px solid var(--color-divider); }
.data-table tr:last-child td { border-bottom: none; }
.data-table tbody tr:hover { background: var(--color-surface-muted); }
.muted { color: var(--color-text-tertiary); }
.empty-cell { text-align: center; padding: var(--space-10); color: var(--color-text-tertiary); }
.detail-cell { max-width: 300px; }
.detail-cell code { display: block; max-width: 300px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: var(--text-xs); color: var(--color-text-secondary); background: var(--color-surface-muted); padding: 3px 7px; border-radius: 4px; }
.status-dot { display: inline-flex; align-items: center; gap: 5px; font-size: var(--text-xs); }
.status-dot::before { content: ''; width: 6px; height: 6px; border-radius: 50%; background: var(--color-success); }
.status-dot.disabled::before { background: var(--color-text-tertiary); }
.action-tag { display: inline-block; padding: 2px 8px; font-size: var(--text-xs); background: var(--color-primary-50); color: var(--color-primary); border-radius: var(--radius-full); }
.link-btn { color: var(--color-text-secondary); font-size: var(--text-sm); margin-right: 10px; }
.link-btn:hover { color: var(--color-primary); }
.link-btn.primary { color: var(--color-primary); }
.pagination { display: flex; align-items: center; justify-content: flex-end; gap: var(--space-3); padding: var(--space-3) var(--space-5); border-top: 1px solid var(--color-divider); font-size: var(--text-sm); color: var(--color-text-secondary); }
.pagination button { padding: 5px 12px; border: 1px solid var(--color-border); border-radius: var(--radius-sm); font-size: var(--text-sm); }
.pagination button:hover:not(:disabled) { border-color: var(--color-primary); color: var(--color-primary); }
.pagination button:disabled { opacity: .4; cursor: not-allowed; }

.dist-row { display: flex; align-items: center; gap: var(--space-3); margin-bottom: var(--space-3); }
.dist-name { width: 80px; font-size: var(--text-sm); color: var(--color-text-secondary); }
.dist-bar { flex: 1; height: 8px; background: var(--color-surface-muted); border-radius: var(--radius-full); overflow: hidden; }
.dist-bar i { display: block; height: 100%; background: var(--color-primary); border-radius: var(--radius-full); }
.dist-count { width: 40px; text-align: right; font-size: var(--text-sm); }

.conv-search { display: flex; align-items: center; gap: 10px; padding: 10px 12px; border: 1px solid var(--color-border); border-radius: var(--radius-sm); color: var(--color-text-tertiary); }
.conv-search input { flex: 1; border: none; outline: none; font-size: var(--text-sm); }
.btn-primary { display: inline-flex; align-items: center; gap: 6px; padding: 8px 16px; background: var(--color-primary); color: #fff; border-radius: var(--radius-sm); font-size: var(--text-sm); }
.btn-primary:hover { background: var(--color-primary-hover); }
.conv-results { margin-top: var(--space-4); }
.conv-row { display: flex; align-items: center; gap: 10px; padding: 11px 12px; border-bottom: 1px solid var(--color-divider); font-size: var(--text-sm); cursor: pointer; }
.conv-row:hover { background: var(--color-surface-muted); }
.conv-row span:nth-child(2) { flex: 1; }

.info-row { display: flex; justify-content: space-between; padding: 11px 0; border-bottom: 1px solid var(--color-divider); font-size: var(--text-sm); }
.info-row span { color: var(--color-text-secondary); }
.cache-actions { display: flex; align-items: center; gap: var(--space-3); margin-top: var(--space-5); }
.hint, .rebuild-tip { font-size: var(--text-xs); color: var(--color-text-tertiary); }
.rebuild-tip { display: flex; align-items: center; gap: 6px; margin-top: var(--space-4); padding: 10px; background: var(--color-primary-50); border-radius: var(--radius-sm); }
.rebuild-tip code { font-family: var(--font-mono); color: var(--color-primary); }

.escalation-card { border: 1px solid var(--color-border); border-radius: var(--radius-sm); padding: var(--space-4); margin-bottom: var(--space-3); }
.esc-head { display: flex; justify-content: space-between; align-items: center; font-size: var(--text-sm); }
.esc-content { font-size: var(--text-sm); color: var(--color-text-secondary); margin: var(--space-3) 0; line-height: 1.7; }
.esc-foot { display: flex; justify-content: space-between; align-items: center; font-size: var(--text-xs); }

.modal-mask { position: fixed; inset: 0; z-index: 3000; background: rgba(15,28,48,.42); display: flex; align-items: center; justify-content: center; padding: 20px; }
.modal { background: #fff; border-radius: var(--radius-lg); padding: var(--space-6); width: 400px; box-shadow: var(--shadow-lg); }
.modal h3 { margin: 0 0 var(--space-3); font-size: var(--text-lg); }
.modal p { font-size: var(--text-sm); color: var(--color-text-secondary); margin: 0; }
.modal-actions { display: flex; justify-content: flex-end; gap: var(--space-3); margin-top: var(--space-5); }

@media (max-width: 800px) { .admin-sidebar { display: none; } .admin-content { padding: var(--space-4); } .admin-topbar { padding: 0 var(--space-4); } }
</style>
