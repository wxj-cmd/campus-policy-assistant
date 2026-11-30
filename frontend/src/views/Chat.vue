<template>
  <div class="chat-layout">
    <!-- 移动端侧栏遮罩 -->
    <div v-if="sidebarOpen" class="mobile-mask" @click="sidebarOpen = false"></div>

    <!-- 左侧对话栏 -->
    <aside class="sidebar" :class="{ open: sidebarOpen, collapsed: sidebarCollapsed }">
      <div class="sidebar-head">
        <BrandMark :compact="sidebarCollapsed" />
        <button class="icon-btn collapse-btn" @click="sidebarCollapsed = !sidebarCollapsed" :title="sidebarCollapsed ? '展开侧栏' : '收起侧栏'">
          <PanelLeftClose v-if="!sidebarCollapsed" :size="18" />
          <PanelLeftOpen v-else :size="18" />
        </button>
        <button class="icon-btn mobile-close" @click="sidebarOpen = false"><X :size="20" /></button>
      </div>

      <button class="new-chat" @click="newConversation" :title="sidebarCollapsed ? '新对话' : ''">
        <SquarePen :size="17" /><span v-if="!sidebarCollapsed">新对话</span>
      </button>

      <template v-if="!sidebarCollapsed">
        <div class="search-box">
          <Search :size="15" />
          <input v-model="searchText" placeholder="搜索对话" />
        </div>
        <div class="conv-list">
          <div v-for="group in groupedConversations" :key="group.label" class="conv-group">
            <div class="group-label">{{ group.label }}</div>
            <div v-for="conv in group.items" :key="conv.id" class="conv-item"
              :class="{ active: conv.id === currentConvId }" @click="switchConversation(conv.id)">
              <MessageSquare :size="15" class="conv-icon" />
              <span class="conv-title truncate">{{ conv.title }}</span>
              <div class="conv-actions">
                <button title="重命名" @click.stop="renameConversation(conv)"><Pencil :size="13" /></button>
                <button title="删除" @click.stop="deleteConversation(conv.id)"><Trash2 :size="13" /></button>
              </div>
            </div>
          </div>
          <EmptyState v-if="!filteredConversations.length" title="暂无对话" description="点击上方「新对话」开始提问" />
        </div>
      </template>

      <div class="sidebar-foot" :class="{ compact: sidebarCollapsed }">
        <div class="user-avatar">{{ auth.displayName.slice(0, 1) || '用' }}</div>
        <template v-if="!sidebarCollapsed">
          <div class="user-info">
            <div class="user-name truncate">{{ auth.displayName }}</div>
            <RoleTag :role="auth.role" />
          </div>
          <button class="icon-btn" title="退出登录" @click="logout"><LogOut :size="17" /></button>
        </template>
      </div>
    </aside>

    <!-- 主区域 -->
    <div class="main-area">
      <!-- 顶栏 -->
      <header class="topbar">
        <button class="icon-btn menu-btn" @click="sidebarOpen = true"><Menu :size="20" /></button>
        <div class="topbar-title truncate">{{ currentTitle }}</div>
        <div class="topbar-actions">
          <router-link to="/policies" class="top-link"><BookOpen :size="16" /><span>政策浏览</span></router-link>
          <router-link v-if="auth.isAdmin" to="/admin" class="top-link"><Settings2 :size="16" /><span>管理后台</span></router-link>
          <button class="top-link" @click="escalate"><Headset :size="16" /><span>联系人工</span></button>
          <div class="user-chip" @click="showProfile = true">
            <div class="user-avatar sm">{{ auth.displayName.slice(0, 1) || '用' }}</div>
            <RoleTag :role="auth.role" />
          </div>
        </div>
      </header>

      <div class="content-row">
        <!-- 消息流 -->
        <section class="message-area">
          <div class="message-list" :class="{ 'with-welcome-bg': !messages.length }" ref="messageListRef" @scroll="onScroll">
            <!-- 欢迎区 -->
            <div v-if="!messages.length" class="welcome">
              <div class="welcome-body">
                <AiAvatar :size="52" />
                <h2>你好，我是攀小智</h2>
                <p class="welcome-desc">我可以帮你查询学校官方制度文件。试试问我：</p>
                <div class="quick-list">
                  <button v-for="q in quickQuestions" :key="q" @click="quickQuestion(q)">
                    <Sparkles :size="14" /> {{ q }}
                  </button>
                </div>
                <div class="trust-note"><ShieldCheck :size="14" /> 本助手依据学校官方制度文件回答，AI 生成内容仅供参考，具体以学校正式发布文件为准</div>
              </div>
            </div>

            <!-- 消息列表 -->
            <div v-else class="messages">
              <div v-for="msg in messages" :key="msg.id || msg._key" class="message" :class="msg.role">
                <div v-if="msg.role === 'assistant'" class="msg-avatar"><AiAvatar :size="32" /></div>
                <div class="msg-main">
                  <div class="msg-meta" v-if="msg.role === 'assistant'">
                    <span class="msg-name">攀小智</span>
                    <span class="msg-time">{{ formatTime(msg.created_at) }}</span>
                  </div>
                  <div class="msg-bubble" :class="{ streaming: msg.streaming }">
                    <div v-if="msg.content" v-html="formatText(msg.content)"></div>
                    <div v-else-if="msg.streaming" class="typing"><i></i><i></i><i></i></div>
                    <span v-if="msg.streaming && msg.content" class="cursor"></span>
                  </div>

                  <template v-if="msg.role === 'assistant' && !msg.streaming">
                    <AgentSteps :steps="msg.agentSteps || []" :active="false" />
                    <div v-if="dedupeSources(msg.sources).length" class="sources">
                      <div class="sources-label"><BookMarked :size="13" /> 参考依据（{{ dedupeSources(msg.sources).length }}）</div>
                      <SourceCard v-for="(src, i) in dedupeSources(msg.sources)" :key="i" :source="src" @preview="openPreview" />
                    </div>
                    <div class="msg-actions">
                      <button title="复制" @click="copyMessage(msg)"><Copy :size="14" /><span>复制</span></button>
                      <button title="重新生成" @click="regenerate(msg)"><RefreshCw :size="14" /><span>重新生成</span></button>
                      <button title="有帮助" :class="{ voted: msg.vote === 'up' }" @click="vote(msg, 'up')"><ThumbsUp :size="14" /></button>
                      <button title="没帮助" :class="{ voted: msg.vote === 'down' }" @click="vote(msg, 'down')"><ThumbsDown :size="14" /></button>
                      <button title="转人工" @click="escalate"><Headset :size="14" /><span>转人工</span></button>
                    </div>
                  </template>
                </div>
              </div>
            </div>
          </div>

          <button v-if="showScrollDown" class="scroll-down" @click="scrollToBottom" title="回到最新"><ArrowDown :size="18" /></button>

          <!-- 输入区 -->
          <div class="composer-wrap">
            <div class="composer">
              <textarea v-model="question" ref="inputRef" rows="1" :placeholder="loading ? '攀小智正在回答…' : '输入政策问题，Enter 发送，Shift+Enter 换行'"
                :disabled="loading" @keydown.enter="onEnter" @input="autoResize"></textarea>
              <div class="composer-actions">
                <div class="composer-left">
                  <span class="composer-hint"><Info :size="13" /> AI 生成内容仅供参考</span>
                </div>
                <button v-if="loading" class="stop-btn" @click="stopGenerating"><Square :size="14" /> 停止</button>
                <button v-else class="send-btn" :disabled="!question.trim()" @click="sendMessage"><Send :size="17" /></button>
              </div>
            </div>
          </div>
        </section>

        <!-- 证据 / 文件预览抽屉 -->
        <aside class="evidence" v-if="evidenceOpen && latestSources.length">
          <div class="evidence-head">
            <span><BookMarked :size="16" /> {{ previewSource ? '文件预览' : '本次回答依据' }}</span>
            <button class="icon-btn" title="关闭" @click="closeEvidence"><X :size="17" /></button>
          </div>
          <div v-if="previewSource" class="preview-bar">
            <button class="preview-back" @click="closePreview">← 依据列表</button>
            <span class="preview-name truncate">{{ previewName }}</span>
            <button class="preview-download" title="下载原文件" @click="downloadSource"><Download :size="15" /></button>
          </div>
          <div class="evidence-body" :class="{ 'preview-body': previewSource }">
            <template v-if="previewSource">
              <PageLoading v-if="docPreview.loading" :text="docPreview.loadingText || '正在打开文件…'" />
              <div v-else-if="docPreview.error" class="preview-error">
                <EmptyState :title="docPreview.error" />
                <button class="preview-download-btn" @click="downloadSource">下载原文件</button>
              </div>
              <iframe v-else-if="docPreview.url" class="pdf-frame" :src="docPreview.url" title="源文件预览"></iframe>
            </template>
            <template v-else>
              <SourceCard v-for="(src, i) in latestSources" :key="i" :source="src" @preview="openPreview" />
            </template>
          </div>
        </aside>
      </div>
    </div>

    <!-- 个人信息弹窗 -->
    <Teleport to="body">
      <div v-if="showProfile" class="modal-mask" @click.self="showProfile = false">
        <div class="modal">
          <h3>个人信息</h3>
          <dl>
            <dt>学号/工号</dt><dd>{{ auth.user?.username || '-' }}</dd>
            <dt>姓名</dt><dd>{{ auth.displayName || '-' }}</dd>
            <dt>角色</dt><dd><RoleTag :role="auth.role" /></dd>
            <dt>学院</dt><dd>{{ auth.user?.college || '-' }}</dd>
          </dl>
          <button class="btn-primary" @click="showProfile = false">关闭</button>
        </div>
      </div>
    </Teleport>
  </div>
</template>

<script setup>
import { ref, computed, nextTick, onMounted, watch } from 'vue'
import { useRouter, useRoute } from 'vue-router'
import {
  Menu, X, SquarePen, Search, MessageSquare, Pencil, Trash2, LogOut, PanelLeftClose, PanelLeftOpen,
  BookOpen, Settings2, Headset, Sparkles, ShieldCheck, BookMarked, Copy, RefreshCw, ThumbsUp,
  ThumbsDown, ArrowDown, Send, Square, Info, Download,
} from 'lucide-vue-next'
import AiAvatar from '@/components/AiAvatar.vue'
import BrandMark from '@/components/BrandMark.vue'
import RoleTag from '@/components/RoleTag.vue'
import SourceCard from '@/components/SourceCard.vue'
import AgentSteps from '@/components/AgentSteps.vue'
import EmptyState from '@/components/EmptyState.vue'
import PageLoading from '@/components/PageLoading.vue'
import { useAuthStore } from '@/stores/auth'
import { conversationApi, escalationApi, policyApi } from '@/api'
import { confirm } from '@/utils/confirm'
import { success, error } from '@/utils/toast'

const router = useRouter()
const route = useRoute()
const auth = useAuthStore()

const conversations = ref([])
const currentConvId = ref(null)
const messages = ref([])
const question = ref('')
const loading = ref(false)
const sidebarOpen = ref(false)
const sidebarCollapsed = ref(false)
const searchText = ref('')
const showScrollDown = ref(false)
const showProfile = ref(false)
const evidenceOpen = ref(true)
const previewSource = ref(null)
const docPreview = ref({ loading: false, url: '', error: '', loadingText: '' })
let previewObjectUrl = ''
const messageListRef = ref(null)
const inputRef = ref(null)
let abortController = null
let msgSeq = 0

const quickQuestions = computed(() => auth.role === 'teacher'
  ? ['教师荣誉与奖励有哪些规定？', '教师职称评审流程是什么？', '科研经费如何报销？', '教职工请假制度如何规定？']
  : ['如何申请奖学金？', '学籍异动需要哪些材料？', '毕业论文答辩流程是什么？', '校园卡如何补办？'])

const currentTitle = computed(() => {
  const conv = conversations.value.find((c) => c.id === currentConvId.value)
  return conv?.title || '攀小智 · 智能政策助手'
})
const filteredConversations = computed(() => {
  const q = searchText.value.trim().toLowerCase()
  const list = q ? conversations.value.filter((c) => c.title.toLowerCase().includes(q)) : conversations.value
  return [...list].sort((a, b) => new Date(b.updated_at || b.created_at) - new Date(a.updated_at || a.created_at))
})
const groupedConversations = computed(() => {
  const now = new Date()
  const groups = [
    { label: '今天', items: [] }, { label: '近 7 天', items: [] }, { label: '更早', items: [] },
  ]
  for (const c of filteredConversations.value) {
    const d = new Date(c.updated_at || c.created_at)
    const days = Math.floor((now - d) / 86400000)
    if (days < 1) groups[0].items.push(c)
    else if (days < 7) groups[1].items.push(c)
    else groups[2].items.push(c)
  }
  return groups.filter((g) => g.items.length)
})
function dedupeSources(list) {
  const seen = new Set()
  const out = []
  for (const src of list || []) {
    const key = src?.source || src?.file_name || src?.title || ''
    if (!key || seen.has(key)) continue
    seen.add(key)
    out.push(src)
  }
  return out
}

const latestSources = computed(() => {
  for (let i = messages.value.length - 1; i >= 0; i--) {
    if (messages.value[i].role === 'assistant' && messages.value[i].sources?.length) {
      return dedupeSources(messages.value[i].sources)
    }
  }
  return []
})

async function loadConversations() {
  try {
    const res = await conversationApi.list()
    conversations.value = res.data.conversations || res.data || []
  } catch { error('加载对话列表失败') }
}

async function newConversation() {
  currentConvId.value = null
  messages.value = []
  sidebarOpen.value = false
  evidenceOpen.value = true
  closePreview()
  nextTick(() => inputRef.value?.focus())
}

async function switchConversation(id) {
  if (currentConvId.value === id) return
  currentConvId.value = id
  sidebarOpen.value = false
  closePreview()
  try {
    const res = await conversationApi.getDetail(id)
    messages.value = (res.data.messages || []).map((m, i) => ({
      ...m, _key: `${id}-${i}`,
      sources: typeof m.sources === 'string' ? JSON.parse(m.sources || '[]') : (m.sources || []),
    }))
    await nextTick()
    scrollToBottom()
  } catch { error('加载对话失败') }
}

async function renameConversation(conv) {
  const name = window.prompt('重命名对话', conv.title)
  if (!name || !name.trim() || name.trim() === conv.title) return
  try {
    await conversationApi.updateTitle(conv.id, name.trim())
    await loadConversations()
    success('已重命名')
  } catch { error('重命名失败') }
}

async function deleteConversation(id) {
  const ok = await confirm({ title: '删除对话', message: '确定要删除该对话吗？此操作不可撤销。', confirmText: '删除', type: 'danger' })
  if (!ok) return
  try {
    await conversationApi.delete(id)
    if (currentConvId.value === id) { currentConvId.value = null; messages.value = [] }
    await loadConversations()
    success('已删除')
  } catch { error('删除失败') }
}

function logout() {
  auth.logout()
  router.push('/login')
}

function onEnter(e) {
  if (e.shiftKey) return
  e.preventDefault()
  sendMessage()
}

function autoResize(e) {
  const el = e.target
  el.style.height = 'auto'
  el.style.height = Math.min(el.scrollHeight, 144) + 'px'
}

async function sendMessage(override) {
  const q = (override || question.value).trim()
  if (!q || loading.value) return
  question.value = ''
  if (inputRef.value) inputRef.value.style.height = 'auto'
  loading.value = true

  messages.value.push({ role: 'user', content: q, _key: `u-${++msgSeq}` })
  if (!currentConvId.value) {
    try {
      const res = await conversationApi.create(q.slice(0, 30))
      currentConvId.value = res.data.id
      await loadConversations()
    } catch { error('创建对话失败'); loading.value = false; return }
  }
  await nextTick()
  scrollToBottom()

  const assistantMsg = { role: 'assistant', content: '', streaming: true, sources: [], agentSteps: [], _key: `a-${++msgSeq}` }
  messages.value.push(assistantMsg)

  try {
    abortController = new AbortController()
    const token = localStorage.getItem('access_token')
    const response = await fetch('/api/chat', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${token}` },
      body: JSON.stringify({ question: q, conversation_id: currentConvId.value, stream: true }),
      signal: abortController.signal,
    })
    if (response.status === 401) {
      auth.logout(); router.push('/login'); return
    }
    if (!response.ok) throw new Error(`HTTP ${response.status}`)

    const reader = response.body.getReader()
    const decoder = new TextDecoder()
    // 模拟查证步骤：首 token 前显示检索中
    assistantMsg.agentSteps = ['分析您的问题', '检索相关制度文件', '生成回答']
    let full = ''
    while (true) {
      const { done, value } = await reader.read()
      if (done) break
      full += decoder.decode(value, { stream: true })
      assistantMsg.content = full
      await nextTick()
      autoScroll()
    }
    assistantMsg.streaming = false
    await loadConversations()
    // 从落库消息取回 sources（流式响应不携带 sources）
    try {
      const detail = await conversationApi.getDetail(currentConvId.value)
      const last = (detail.data.messages || []).filter((m) => m.role === 'assistant').slice(-1)[0]
      if (last) assistantMsg.sources = typeof last.sources === 'string' ? JSON.parse(last.sources || '[]') : (last.sources || [])
    } catch { /* 静默 */ }
  } catch (e) {
    if (e.name === 'AbortError') {
      assistantMsg.content = (assistantMsg.content || '') + '\n\n（已停止生成）'
    } else {
      assistantMsg.content = '抱歉，请求失败，请稍后重试。'
      error('请求失败，请稍后重试')
    }
    assistantMsg.streaming = false
  } finally {
    loading.value = false
    abortController = null
    await nextTick()
    scrollToBottom()
  }
}

function stopGenerating() {
  if (abortController) { abortController.abort(); abortController = null }
  loading.value = false
}

function regenerate(msg) {
  const idx = messages.value.indexOf(msg)
  const prev = messages.value.slice(0, idx).reverse().find((m) => m.role === 'user')
  if (prev) {
    messages.value.splice(idx, 1)
    sendMessage(prev.content)
  }
}

function closeEvidence() {
  evidenceOpen.value = false
  closePreview()
}

const previewName = computed(() =>
  previewSource.value?.source || previewSource.value?.file_name || previewSource.value?.title || '源文件')

function releasePreviewUrl() {
  if (previewObjectUrl) {
    URL.revokeObjectURL(previewObjectUrl)
    previewObjectUrl = ''
  }
}

function closePreview() {
  releasePreviewUrl()
  previewSource.value = null
}

async function openPreview(src) {
  releasePreviewUrl()
  previewSource.value = src
  evidenceOpen.value = true
  const name = previewName.value
  const isWord = /\.(doc|docx)$/i.test(name)
  docPreview.value = {
    loading: true,
    url: '',
    error: '',
    loadingText: isWord ? '正在转换文档，首次打开约需数秒…' : '正在打开文件…',
  }
  try {
    const res = await policyApi.previewBlob(name)
    const blob = new Blob([res.data], { type: res.data.type || 'application/pdf' })
    previewObjectUrl = URL.createObjectURL(blob)
    docPreview.value = { loading: false, url: previewObjectUrl, error: '' }
  } catch (e) {
    const detail = e?.response?.data instanceof Blob
      ? JSON.parse(await e.response.data.text()).detail : null
    docPreview.value = {
      loading: false,
      url: '',
      error: detail || '文件预览失败，请下载原文件查看',
    }
  }
}

async function downloadSource() {
  const name = previewName.value
  if (!name) return
  try {
    const res = await policyApi.fileBlob(name)
    const blob = new Blob([res.data])
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = name
    document.body.appendChild(a)
    a.click()
    a.remove()
    setTimeout(() => URL.revokeObjectURL(url), 1000)
  } catch {
    error('下载失败，请稍后重试')
  }
}

async function copyMessage(msg) {
  try {
    await navigator.clipboard.writeText(stripSourceBlock(msg.content).replace(/\*\*/g, ''))
    success('已复制')
  } catch { error('复制失败') }
}

function vote(msg, type) {
  msg.vote = msg.vote === type ? null : type
  success(msg.vote ? '感谢您的反馈' : '已取消反馈')
}

async function escalate() {
  const ok = await confirm({ title: '转接人工客服', message: '确定要转接人工客服吗？您最近的问题将一并提交给管理员。' })
  if (!ok) return
  try {
    const lastQuestion = [...messages.value].reverse().find((m) => m.role === 'user')?.content || ''
    await escalationApi.submit({ question: lastQuestion, reason: '用户在问答页请求人工协助', conversation_id: currentConvId.value })
    success('已提交转人工申请，工作人员将尽快与您联系')
  } catch { error('提交失败，请稍后重试') }
}

function quickQuestion(q) { sendMessage(q) }

function stripSourceBlock(text) {
  // 模型按提示词会在末尾附「参考依据：《…》」，与下方来源卡片重复，统一由卡片呈现
  return (text || '').replace(/(?:\r?\n){1,}\s*参考依据[：:][\s\S]*$/, '').trim()
}

function formatText(text) {
  if (!text) return ''
  let result = stripSourceBlock(text)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
  result = result.replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')
  return '<p>' + result.replace(/\n\n/g, '</p><p>').replace(/\n/g, '<br>') + '</p>'
}

function formatTime(time) {
  if (!time) return ''
  const d = new Date(time)
  const diff = new Date() - d
  if (diff < 86400000) return d.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' })
  return d.toLocaleDateString('zh-CN', { month: 'short', day: 'numeric' })
}

function onScroll() {
  if (!messageListRef.value) return
  const el = messageListRef.value
  showScrollDown.value = el.scrollHeight - el.scrollTop - el.clientHeight > 160
}
function autoScroll() {
  const el = messageListRef.value
  if (!el) return
  if (el.scrollHeight - el.scrollTop - el.clientHeight < 160) scrollToBottom()
}
function scrollToBottom() {
  nextTick(() => {
    if (messageListRef.value) messageListRef.value.scrollTop = messageListRef.value.scrollHeight
  })
}

watch(() => latestSources.value.length, (n) => {
  if (n) {
    evidenceOpen.value = true
    closePreview()
  }
})
onMounted(async () => {
  await loadConversations()
  if (route.query.q) {
    question.value = route.query.q
    router.replace({ path: '/chat' })
  }
  nextTick(() => inputRef.value?.focus())
})
</script>

<style scoped>
.chat-layout { display: flex; height: 100vh; overflow: hidden; background: var(--color-bg); }
.mobile-mask { display: none; }

/* 侧栏 */
.sidebar { width: var(--sidebar-width); flex-shrink: 0; background: var(--color-surface); border-right: 1px solid var(--color-border); display: flex; flex-direction: column; transition: width var(--duration) var(--ease); }
.sidebar.collapsed { width: var(--sidebar-collapsed); }
.sidebar-head { display: flex; align-items: center; justify-content: space-between; padding: var(--space-4); min-height: 68px; }
.icon-btn { width: 32px; height: 32px; display: flex; align-items: center; justify-content: center; border-radius: var(--radius-sm); color: var(--color-text-secondary); }
.icon-btn:hover { background: var(--color-surface-muted); color: var(--color-text); }
.mobile-close { display: none; }
.new-chat { margin: 0 var(--space-3) var(--space-3); padding: 10px; display: flex; align-items: center; justify-content: center; gap: 8px; border: 1px solid var(--color-primary); background: var(--color-primary-50); color: var(--color-primary); border-radius: var(--radius-sm); font-weight: 500; font-size: var(--text-sm); }
.new-chat:hover { background: var(--color-primary-100); }
.search-box { margin: 0 var(--space-3) var(--space-3); display: flex; align-items: center; gap: 7px; padding: 7px 10px; background: var(--color-surface-muted); border-radius: var(--radius-sm); color: var(--color-text-tertiary); }
.search-box input { flex: 1; min-width: 0; border: none; outline: none; background: transparent; font-size: var(--text-sm); }
.conv-list { flex: 1; overflow-y: auto; padding: 0 var(--space-2); }
.group-label { padding: var(--space-3) var(--space-2) 6px; font-size: var(--text-xs); color: var(--color-text-tertiary); font-weight: 500; }
.conv-item { display: flex; align-items: center; gap: 8px; padding: 9px var(--space-2); border-radius: var(--radius-sm); cursor: pointer; color: var(--color-text-secondary); }
.conv-item:hover { background: var(--color-surface-muted); }
.conv-item.active { background: var(--color-primary-50); color: var(--color-primary); }
.conv-icon { flex-shrink: 0; }
.conv-title { flex: 1; font-size: var(--text-sm); }
.conv-actions { display: none; gap: 2px; }
.conv-item:hover .conv-actions { display: flex; }
.conv-actions button { display: flex; padding: 3px; border-radius: 4px; color: var(--color-text-tertiary); }
.conv-actions button:hover { background: var(--color-surface); color: var(--color-text); }
.conv-actions button:last-child:hover { color: var(--color-danger); }
.sidebar-foot { display: flex; align-items: center; gap: 9px; padding: var(--space-3) var(--space-4); border-top: 1px solid var(--color-divider); }
.sidebar-foot.compact { justify-content: center; padding: var(--space-3) 0; }
.user-avatar { width: 32px; height: 32px; border-radius: 50%; background: var(--color-primary-50); color: var(--color-primary); display: flex; align-items: center; justify-content: center; font-size: var(--text-sm); font-weight: 600; flex-shrink: 0; }
.user-avatar.sm { width: 26px; height: 26px; font-size: var(--text-xs); }
.user-info { flex: 1; min-width: 0; }
.user-name { font-size: var(--text-sm); font-weight: 500; margin-bottom: 2px; }

/* 主区域 */
.main-area { flex: 1; min-width: 0; display: flex; flex-direction: column; }
.topbar { height: var(--header-height); flex-shrink: 0; display: flex; align-items: center; gap: var(--space-3); padding: 0 var(--space-5); background: var(--color-surface); border-bottom: 1px solid var(--color-border); }
.menu-btn { display: none; }
.topbar-title { font-size: var(--text-md); font-weight: 500; flex: 1; }
.topbar-actions { display: flex; align-items: center; gap: var(--space-1); }
.top-link { display: flex; align-items: center; gap: 6px; padding: 7px 10px; border-radius: var(--radius-sm); font-size: var(--text-sm); color: var(--color-text-secondary); text-decoration: none; }
.top-link:hover { background: var(--color-surface-muted); color: var(--color-primary); text-decoration: none; }
.user-chip { display: flex; align-items: center; gap: 7px; margin-left: var(--space-2); padding-left: var(--space-3); border-left: 1px solid var(--color-border); cursor: pointer; }
.content-row { flex: 1; display: flex; min-height: 0; }

/* 消息区 */
.message-area { flex: 1; min-width: 0; display: flex; flex-direction: column; position: relative; }
.message-list { flex: 1; overflow-y: auto; padding: var(--space-6) var(--space-5); scroll-behavior: smooth; }
.message-list.with-welcome-bg { display: flex; flex-direction: column; background-image: url('@/assets/brand/welcome-banner.jpg'); background-size: cover; background-position: center; background-repeat: no-repeat; }
.welcome { flex: 1; width: 100%; max-width: 760px; margin: 0 auto; display: flex; align-items: center; justify-content: center; }
.welcome-body { position: relative; width: 100%; text-align: center; padding: var(--space-8) var(--space-6); background: rgba(255,255,255,.82); backdrop-filter: blur(8px); border: 1px solid rgba(255,255,255,.75); border-radius: var(--radius-lg); box-shadow: var(--shadow-sm); }
.welcome-body h2 { font-size: var(--text-xl); margin: var(--space-3) 0 var(--space-2); color: var(--color-brand-deep); }
.welcome-desc { color: var(--color-text-secondary); margin: 0 0 var(--space-5); }
.quick-list { display: grid; grid-template-columns: repeat(2, 1fr); gap: var(--space-3); max-width: 600px; margin: 0 auto; }
.quick-list button { display: flex; align-items: center; gap: 8px; padding: 12px 14px; text-align: left; background: var(--color-surface); border: 1px solid var(--color-border); border-radius: var(--radius-md); font-size: var(--text-sm); color: var(--color-text); box-shadow: var(--shadow-xs); }
.quick-list button:hover { border-color: var(--color-primary); color: var(--color-primary); }
.quick-list svg { color: var(--color-primary); flex-shrink: 0; }
.trust-note { display: inline-flex; align-items: center; gap: 6px; margin-top: var(--space-5); font-size: var(--text-xs); color: var(--color-text-tertiary); }
.messages { max-width: var(--content-max); margin: 0 auto; }
.message { display: flex; gap: var(--space-3); margin-bottom: var(--space-6); }
.message.user { justify-content: flex-end; }
.msg-avatar { flex-shrink: 0; padding-top: 2px; }
.msg-main { max-width: min(100%, 720px); min-width: 0; }
.message.user .msg-main { max-width: 72%; }
.msg-meta { display: flex; align-items: center; gap: 8px; margin-bottom: 6px; }
.msg-name { font-size: var(--text-sm); font-weight: 500; }
.msg-time { font-size: var(--text-xs); color: var(--color-text-tertiary); }
.msg-bubble { padding: 12px 16px; border-radius: var(--radius-lg); background: var(--color-surface); border: 1px solid var(--color-border); font-size: var(--text-base); line-height: 1.8; word-break: break-word; box-shadow: var(--shadow-xs); }
.message.user .msg-bubble { background: var(--color-primary-50); border-color: transparent; border-top-right-radius: 4px; }
.message.assistant .msg-bubble { border-top-left-radius: 4px; }
.msg-bubble p { margin: 0 0 8px; }
.msg-bubble p:last-child { margin-bottom: 0; }
.msg-bubble strong { font-weight: 600; color: var(--color-brand-deep); }
.cursor { display: inline-block; width: 2px; height: 15px; background: var(--color-primary); vertical-align: middle; animation: blink 1s step-end infinite; }
@keyframes blink { 50% { opacity: 0; } }
.typing { display: flex; gap: 4px; padding: 4px 0; }
.typing i { width: 6px; height: 6px; border-radius: 50%; background: var(--color-primary); animation: bounce 1.2s infinite; }
.typing i:nth-child(2) { animation-delay: .2s; }
.typing i:nth-child(3) { animation-delay: .4s; }
@keyframes bounce { 0%,60%,100% { transform: translateY(0); opacity: .4; } 30% { transform: translateY(-5px); opacity: 1; } }

.agent-steps, .sources { margin-top: var(--space-3); }
.sources { display: flex; flex-direction: column; gap: 6px; }
.sources-label { display: flex; align-items: center; gap: 5px; font-size: var(--text-xs); color: var(--color-text-secondary); font-weight: 500; }
.msg-actions { display: flex; gap: var(--space-1); margin-top: var(--space-3); }
.msg-actions button { display: flex; align-items: center; gap: 5px; padding: 5px 8px; border-radius: var(--radius-sm); color: var(--color-text-tertiary); font-size: var(--text-xs); }
.msg-actions button:hover { background: var(--color-surface-muted); color: var(--color-text); }
.msg-actions button.voted { color: var(--color-primary); background: var(--color-primary-50); }
.scroll-down { position: absolute; bottom: 116px; left: 50%; transform: translateX(-50%); width: 34px; height: 34px; border-radius: 50%; background: var(--color-surface); border: 1px solid var(--color-border); box-shadow: var(--shadow-sm); display: flex; align-items: center; justify-content: center; color: var(--color-text-secondary); z-index: 2; }
.scroll-down:hover { color: var(--color-primary); }

/* 输入区 */
.composer-wrap { padding: 0 var(--space-5) var(--space-5); background: var(--color-bg); }
.composer { max-width: var(--content-max); margin: 0 auto; background: var(--color-surface); border: 1px solid var(--color-border); border-radius: var(--radius-lg); padding: var(--space-3); box-shadow: var(--shadow-sm); transition: border-color var(--duration-fast); }
.composer:focus-within { border-color: var(--color-primary-100); }
.composer textarea { width: 100%; border: none; outline: none; resize: none; background: transparent; font-size: var(--text-base); line-height: 1.6; max-height: 144px; }
.composer textarea::placeholder { color: var(--color-text-tertiary); }
.composer-actions { display: flex; align-items: center; justify-content: space-between; margin-top: var(--space-2); }
.composer-hint { display: flex; align-items: center; gap: 5px; font-size: var(--text-xs); color: var(--color-text-tertiary); }
.send-btn, .stop-btn { display: flex; align-items: center; justify-content: center; gap: 5px; width: 34px; height: 34px; border-radius: 50%; background: var(--color-primary); color: #fff; }
.send-btn:hover:not(:disabled) { background: var(--color-primary-hover); }
.send-btn:disabled { background: var(--color-border); color: var(--color-text-tertiary); cursor: not-allowed; }
.stop-btn { width: auto; padding: 0 12px; border-radius: var(--radius-sm); background: var(--color-text-secondary); font-size: var(--text-xs); }

/* 证据抽屉 */
.evidence { width: 460px; flex-shrink: 0; border-left: 1px solid var(--color-border); background: var(--color-surface); display: flex; flex-direction: column; }
.evidence-head { display: flex; align-items: center; justify-content: space-between; padding: var(--space-4); border-bottom: 1px solid var(--color-divider); font-size: var(--text-sm); font-weight: 500; }
.evidence-head span { display: flex; align-items: center; gap: 7px; }
.evidence-body { flex: 1; overflow-y: auto; padding: var(--space-3); display: flex; flex-direction: column; gap: 8px; }
.preview-bar { display: flex; align-items: center; gap: 10px; padding: 8px var(--space-4); border-bottom: 1px solid var(--color-divider); background: var(--color-surface-muted); }
.preview-back { font-size: var(--text-xs); color: var(--color-primary); white-space: nowrap; }
.preview-back:hover { text-decoration: underline; }
.preview-name { flex: 1; font-size: var(--text-xs); color: var(--color-text-secondary); min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.preview-download { display: flex; color: var(--color-text-secondary); flex-shrink: 0; }
.preview-download:hover { color: var(--color-primary); }
.evidence-body.preview-body { padding: 0; flex: 1; min-height: 0; }
.pdf-frame { width: 100%; height: 100%; border: none; background: #fff; }
.preview-error { display: flex; flex-direction: column; align-items: center; gap: var(--space-3); padding: var(--space-6) var(--space-4); text-align: center; }
.preview-download-btn { padding: 8px 16px; border-radius: var(--radius-sm); background: var(--color-primary); color: #fff; font-size: var(--text-sm); }

/* 弹窗 */
.modal-mask { position: fixed; inset: 0; z-index: 3000; background: rgba(15,28,48,.42); display: flex; align-items: center; justify-content: center; padding: 20px; }
.modal { background: #fff; border-radius: var(--radius-lg); padding: var(--space-6); min-width: 320px; box-shadow: var(--shadow-lg); }
.modal h3 { margin: 0 0 var(--space-5); font-size: var(--text-lg); }
.modal dl { display: grid; grid-template-columns: 90px 1fr; gap: 10px; margin: 0 0 var(--space-5); font-size: var(--text-sm); }
.modal dt { color: var(--color-text-tertiary); }
.modal dd { margin: 0; }
.btn-primary { padding: 8px 20px; background: var(--color-primary); color: #fff; border-radius: var(--radius-sm); float: right; }

@media (max-width: 1100px) {
  .evidence {
    position: fixed;
    right: 0;
    top: 0;
    bottom: 0;
    z-index: 200;
    width: min(520px, 94vw);
    box-shadow: var(--shadow-lg);
  }
}
@media (max-width: 800px) {
  .sidebar { position: fixed; z-index: 100; left: 0; top: 0; bottom: 0; transform: translateX(-100%); transition: transform var(--duration); box-shadow: var(--shadow-lg); }
  .sidebar.open { transform: translateX(0); }
  .sidebar.collapsed { width: var(--sidebar-width); }
  .mobile-mask { display: block; position: fixed; inset: 0; background: rgba(15,28,48,.4); z-index: 99; }
  .mobile-close { display: flex; }
  .collapse-btn { display: none; }
  .menu-btn { display: flex; }
  .top-link span { display: none; }
  .message-list { padding: var(--space-4) var(--space-3); }
  .composer-wrap { padding: 0 var(--space-3) var(--space-3); }
  .quick-list { grid-template-columns: 1fr; }
  .welcome-body { padding: var(--space-6) var(--space-4); }
}
</style>
