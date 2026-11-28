<template>
  <div class="chat-layout">
    <!-- 侧边栏遮罩（移动端） -->
    <div class="sidebar-overlay" v-if="sidebarOpen" @click="closeSidebar" />

    <!-- 左侧：对话列表 -->
    <div class="sidebar" :class="{ 'sidebar-open': sidebarOpen, collapsed: sidebarCollapsed }">
      <div class="sidebar-header">
        <h2>💬 智能问答</h2>
        <el-button type="primary" :icon="Plus" @click="newConversation" round>
          新建对话
        </el-button>
      </div>

      <div class="conversation-list">
        <div
          v-for="conv in conversations"
          :key="conv.id"
          class="conversation-item"
          :class="{ active: currentConvId === conv.id }"
          @click="switchConversation(conv.id)"
        >
          <div class="conv-title">{{ conv.title }}</div>
          <div class="conv-meta">
            <span>{{ formatTime(conv.updated_at) }}</span>
            <el-button
              text
              type="danger"
              size="small"
              :icon="Delete"
              @click.stop="deleteConversation(conv.id)"
            />
          </div>
        </div>

        <div v-if="conversations.length === 0" class="empty-list">
          <el-empty description="暂无对话" :image-size="80" />
        </div>
      </div>
    </div>

    <!-- 右侧：聊天区域 -->
    <div class="main-area">
      <!-- 顶部导航 -->
      <div class="top-bar">
        <el-button text :icon="Menu" @click="openSidebar" class="menu-btn" />
        <el-button text :icon="Fold" @click="sidebarCollapsed = !sidebarCollapsed" class="fold-btn" />
        <div class="top-bar-right">
          <el-tag v-if="authStore.role === 'teacher'" type="warning">教师</el-tag>
          <el-tag v-else type="primary">学生</el-tag>
          <el-button v-if="authStore.isAdmin" text :icon="Setting" @click="$router.push('/admin')">
            后台管理
          </el-button>
          <el-dropdown @command="handleCommand">
            <span class="user-dropdown">
              {{ authStore.displayName }}
              <el-icon><ArrowDown /></el-icon>
            </span>
            <template #dropdown>
              <el-dropdown-menu>
                <el-dropdown-item command="profile">
                  <el-icon><User /></el-icon>个人信息
                </el-dropdown-item>
                <el-dropdown-item command="logout" divided>
                  <el-icon><SwitchButton /></el-icon>退出登录
                </el-dropdown-item>
              </el-dropdown-menu>
            </template>
          </el-dropdown>
        </div>
      </div>

      <!-- 消息列表 -->
      <div class="message-list" ref="messageListRef">
        <div v-if="messages.length === 0" class="welcome">
          <div class="welcome-icon">🎓</div>
          <h2>你好，我是攀小智</h2>
          <p>基于学校官方文档为你提供准确、专业的问答服务</p>
          <div class="suggestions">
            <el-tag
              v-for="s in suggestions"
              :key="s"
              class="suggestion-tag"
              @click="quickQuestion(s)"
            >
              {{ s }}
            </el-tag>
          </div>
        </div>

        <div
          v-for="(msg, index) in messages"
          :key="index"
          class="message"
          :class="msg.role"
        >
          <div class="avatar">
            {{ msg.role === 'user' ? '我' : '智' }}
          </div>
          <div class="bubble" v-html="formatText(msg.content)"></div>
        </div>

        <!-- 加载中 -->
        <div v-if="loading" class="message bot">
          <div class="avatar">智</div>
          <div class="bubble">
            <span class="typing-dots">
              <span></span><span></span><span></span>
            </span>
          </div>
        </div>
      </div>

      <!-- 输入区域 -->
      <div class="input-area">
        <div class="input-wrapper">
          <el-input
            v-model="question"
            type="textarea"
            :rows="2"
            placeholder="请输入问题..."
            @keydown.enter.exact.prevent="sendMessage"
            :disabled="loading"
          />
          <el-button
            v-if="loading"
            type="danger"
            @click="stopGenerating"
            class="send-btn"
          >
            停止
          </el-button>
          <el-button
            v-else
            type="primary"
            :icon="Promotion"
            @click="sendMessage"
            class="send-btn"
            circle
          />
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
import { ref, onMounted, nextTick, watch } from 'vue'
import { useRouter } from 'vue-router'
import {
  Plus, Delete, Fold, Setting, User, SwitchButton,
  ArrowDown, Promotion, Menu,
} from '@element-plus/icons-vue'
import { useAuthStore } from '@/stores/auth'
import { conversationApi, chatApi } from '@/api'
import { ElMessage, ElMessageBox } from 'element-plus'

const router = useRouter()
const authStore = useAuthStore()

const sidebarCollapsed = ref(false)
const sidebarOpen = ref(false)
const conversations = ref([])
const currentConvId = ref(null)
const messages = ref([])
const question = ref('')
const loading = ref(false)
const messageListRef = ref(null)

const suggestions = [
  '如何办理转专业？',
  '奖学金评定标准是什么？',
  '学生违纪如何处理？',
  '毕业论文有什么要求？',
]

// 加载对话列表
async function loadConversations() {
  try {
    const res = await conversationApi.list()
    conversations.value = res.data
  } catch {
    // 忽略
  }
}

// 新建对话
async function newConversation() {
  try {
    const res = await conversationApi.create()
    currentConvId.value = res.data.id
    messages.value = []
    await loadConversations()
    await nextTick()
    scrollToBottom()
  } catch {
    ElMessage.error('创建对话失败')
  }
}

// 切换对话
async function switchConversation(convId) {
  if (currentConvId.value === convId) return
  currentConvId.value = convId
  sidebarOpen.value = false
  try {
    const res = await conversationApi.getDetail(convId)
    messages.value = res.data.messages || []
    await nextTick()
    scrollToBottom()
  } catch {
    ElMessage.error('加载对话失败')
  }
}

// 打开侧边栏（移动端）
function openSidebar() {
  sidebarOpen.value = true
}

// 关闭侧边栏（移动端）
function closeSidebar() {
  sidebarOpen.value = false
}

// 删除对话
async function deleteConversation(convId) {
  try {
    await ElMessageBox.confirm('确定要删除该对话吗？', '提示', {
      type: 'warning',
      confirmButtonText: '删除',
      cancelButtonText: '取消',
    })
    await conversationApi.delete(convId)
    if (currentConvId.value === convId) {
      currentConvId.value = null
      messages.value = []
    }
    await loadConversations()
    ElMessage.success('已删除')
  } catch {
    // 取消删除
  }
}

// 中止控制器
let abortController = null

// 停止生成
function stopGenerating() {
  if (abortController) {
    abortController.abort()
    abortController = null
  }
  loading.value = false
}

// 发送消息
async function sendMessage() {
  const q = question.value.trim()
  if (!q || loading.value) return

  question.value = ''
  loading.value = true

  // 添加用户消息
  messages.value.push({ role: 'user', content: q })

  // 如果没有当前对话，自动创建
  if (!currentConvId.value) {
    try {
      const res = await conversationApi.create(q.slice(0, 30))
      currentConvId.value = res.data.id
      await loadConversations()
    } catch {
      ElMessage.error('创建对话失败')
      loading.value = false
      return
    }
  }

  await nextTick()
  scrollToBottom()

  try {
    // 使用 AbortController 支持中断
    abortController = new AbortController()
    const token = localStorage.getItem('access_token')
    const response = await fetch('/api/chat', {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'Authorization': `Bearer ${token}`,
      },
      body: JSON.stringify({
        question: q,
        conversation_id: currentConvId.value,
        stream: true,
      }),
      signal: abortController.signal,
    })

    if (!response.ok) {
      if (response.status === 401) {
        ElMessage.error('登录已过期，请重新登录')
        authStore.logout()
        router.push('/login')
        return
      }
      throw new Error(`HTTP ${response.status}`)
    }

    const reader = response.body.getReader()
    const decoder = new TextDecoder()
    let answer = ''

    // 添加空的助手消息
    messages.value.push({ role: 'assistant', content: '' })
    const msgIndex = messages.value.length - 1

    while (true) {
      const { done, value } = await reader.read()
      if (done) break
      answer += decoder.decode(value, { stream: true })
      messages.value[msgIndex].content = answer
      await nextTick()
      scrollToBottom()
    }

    // 刷新对话列表（标题可能已更新）
    await loadConversations()
  } catch (e) {
    if (e.name === 'AbortError') {
      // 用户主动中断，不报错
    } else {
      messages.value.push({ role: 'assistant', content: '❌ 请求失败，请稍后重试' })
    }
  } finally {
    loading.value = false
    abortController = null
    await nextTick()
    scrollToBottom()
  }
}

// 快捷提问
function quickQuestion(q) {
  question.value = q
  sendMessage()
}

// 格式化文本：纯文本 + 加粗渲染（豆包风格，不使用 marked.js）
// 后端已清洗掉所有 Markdown 语法，前端只需处理 **text** → <strong>
function formatText(text) {
  if (!text) return ''

  // 1. HTML 转义，防止 XSS
  let result = text
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')

  // 2. **文本** → <strong>文本</strong>（豆包风格：仅加粗强调）
  result = result.replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')

  // 3. 双换行 → 段落分隔，单换行 → <br>
  result = result
    .replace(/\n\n/g, '</p><p>')
    .replace(/\n/g, '<br>')

  return '<p>' + result + '</p>'
}

// 格式化时间
function formatTime(time) {
  if (!time) return ''
  const d = new Date(time)
  const now = new Date()
  const diff = now - d
  if (diff < 86400000) return d.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' })
  return d.toLocaleDateString('zh-CN', { month: 'short', day: 'numeric' })
}

// 滚动到底部
function scrollToBottom() {
  nextTick(() => {
    if (messageListRef.value) {
      messageListRef.value.scrollTop = messageListRef.value.scrollHeight
    }
  })
}

// 下拉菜单命令
function handleCommand(command) {
  if (command === 'logout') {
    authStore.logout()
    router.push('/login')
  } else if (command === 'profile') {
    ElMessageBox.alert(
      `学号/工号：${authStore.user?.username || '-'}<br>姓名：${authStore.displayName || '-'}<br>角色：${authStore.role === 'teacher' ? '教师' : authStore.role === 'student' ? '学生' : '管理员'}<br>学院：${authStore.user?.college || '-'}`,
      '个人信息',
      { dangerouslyUseHTMLString: true, confirmButtonText: '知道了' }
    )
  }
}

onMounted(() => {
  loadConversations()
})
</script>

<style scoped>
.chat-layout {
  display: flex;
  height: 100vh;
  background: #f5f7fa;
  overflow: hidden;
}

/* 侧边栏遮罩（移动端） */
.sidebar-overlay {
  position: fixed;
  top: 0;
  left: 0;
  right: 0;
  bottom: 0;
  background: rgba(0, 0, 0, 0.5);
  z-index: 998;
  display: none;
}

@media (max-width: 768px) {
  .sidebar-overlay {
    display: block;
  }
}

/* 侧边栏 */
.sidebar {
  width: 280px;
  background: #fff;
  border-right: 1px solid #e8e8e8;
  display: flex;
  flex-direction: column;
  transition: transform 0.3s, width 0.3s;
  flex-shrink: 0;
  z-index: 999;
}

.sidebar.collapsed {
  width: 0;
  overflow: hidden;
}

@media (max-width: 768px) {
  .sidebar {
    position: fixed;
    top: 0;
    left: 0;
    bottom: 0;
    width: 280px;
    transform: translateX(-100%);
    box-shadow: 2px 0 10px rgba(0, 0, 0, 0.1);
  }

  .sidebar.sidebar-open {
    transform: translateX(0);
  }

  .sidebar.collapsed {
    display: none;
  }
}

.sidebar-header {
  padding: 16px;
  border-bottom: 1px solid #e8e8e8;
}

.sidebar-header h2 {
  font-size: 16px;
  color: #333;
  margin-bottom: 12px;
}

.sidebar-header .el-button {
  width: 100%;
}

.conversation-list {
  flex: 1;
  overflow-y: auto;
  padding: 8px;
}

.conversation-item {
  padding: 10px 12px;
  border-radius: 8px;
  cursor: pointer;
  margin-bottom: 4px;
  transition: background 0.2s;
}

.conversation-item:hover {
  background: #f5f7fa;
}

.conversation-item.active {
  background: #ecf5ff;
}

.conv-title {
  font-size: 14px;
  color: #333;
  margin-bottom: 4px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.conv-meta {
  display: flex;
  justify-content: space-between;
  align-items: center;
  font-size: 12px;
  color: #999;
}

.empty-list {
  padding: 40px 0;
}

/* 主区域 */
.main-area {
  flex: 1;
  display: flex;
  flex-direction: column;
  min-width: 0;
}

.top-bar {
  height: 56px;
  background: #fff;
  border-bottom: 1px solid #e8e8e8;
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 0 16px;
  flex-shrink: 0;
}

.menu-btn {
  display: none;
}

.fold-btn {
  display: flex;
}

@media (max-width: 768px) {
  .menu-btn {
    display: flex;
  }

  .fold-btn {
    display: none;
  }
}

.top-bar-right {
  display: flex;
  align-items: center;
  gap: 12px;
}

.user-dropdown {
  cursor: pointer;
  display: flex;
  align-items: center;
  gap: 4px;
  color: #333;
  font-size: 14px;
}

/* 消息列表 */
.message-list {
  flex: 1;
  overflow-y: auto;
  padding: 20px 0;
}

.welcome {
  text-align: center;
  padding: 60px 20px;
  color: #888;
}

.welcome-icon {
  font-size: 64px;
  margin-bottom: 16px;
}

.welcome h2 {
  font-size: 24px;
  color: #333;
  margin-bottom: 8px;
  font-weight: 400;
}

.welcome p {
  font-size: 15px;
  color: #999;
  margin-bottom: 24px;
}

.suggestions {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 8px;
}

.suggestion-tag {
  cursor: pointer;
  padding: 6px 12px;
  font-size: 13px;
}

.message {
  display: flex;
  gap: 12px;
  margin-bottom: 20px;
  padding: 0 20px;
  max-width: 800px;
  margin-left: auto;
  margin-right: auto;
}

.message.user {
  flex-direction: row-reverse;
}

.avatar {
  width: 36px;
  height: 36px;
  border-radius: 50%;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 13px;
  color: #fff;
  flex-shrink: 0;
  font-weight: bold;
}

.message.bot .avatar {
  background: linear-gradient(135deg, #667eea, #764ba2);
}

.message.user .avatar {
  background: #52c41a;
}

.bubble {
  max-width: 600px;
  padding: 12px 16px;
  border-radius: 14px;
  line-height: 1.7;
  font-size: 15px;
  word-break: break-word;
}

.message.bot .bubble {
  background: #fff;
  color: #333;
  border: 1px solid #e8e8e8;
  border-top-left-radius: 4px;
  box-shadow: 0 1px 2px rgba(0, 0, 0, 0.03);
}

.message.user .bubble {
  background: #667eea;
  color: #fff;
  border-top-right-radius: 4px;
}

/* 消息内容样式 */
.message .bubble :deep(p) {
  margin: 0 0 10px 0;
  line-height: 1.7;
  color: inherit;
}

.message .bubble :deep(p:last-child) {
  margin-bottom: 0;
}

.message .bubble :deep(h2) {
  font-size: 18px;
  font-weight: 600;
  color: inherit;
  margin: 16px 0 10px 0;
  padding-bottom: 6px;
  border-bottom: 1px solid #e8e8e8;
}

.message .bubble :deep(h3) {
  font-size: 16px;
  font-weight: 600;
  color: inherit;
  margin: 14px 0 8px 0;
  padding-bottom: 4px;
  border-bottom: 1px solid #f0f0f0;
}

.message .bubble :deep(h4) {
  font-size: 15px;
  font-weight: 600;
  color: inherit;
  margin: 12px 0 6px 0;
}

.message .bubble :deep(ul),
.message .bubble :deep(ol) {
  margin: 6px 0 10px 0;
  padding-left: 24px;
  list-style: disc;
  color: inherit;
}

.message .bubble :deep(ol) {
  list-style: decimal;
}

.message .bubble :deep(li) {
  margin-bottom: 4px;
  line-height: 1.7;
}

.message .bubble :deep(strong) {
  font-weight: 600;
  color: inherit;
}

.message .bubble :deep(blockquote) {
  margin: 10px 0;
  padding: 10px 14px;
  border-left: 4px solid #409eff;
  background: #f5f7fa;
  border-radius: 0 6px 6px 0;
  font-style: italic;
  color: #666;
}

.message .bubble :deep(hr) {
  margin: 16px 0;
  border: none;
  border-top: 1px solid #e8e8e8;
  width: 80%;
}

.message .bubble :deep(code) {
  background: #f6f8fa;
  border: 1px solid #e8e8e8;
  border-radius: 3px;
  padding: 1px 4px;
  font-size: 13px;
}

.message .bubble :deep(pre) {
  background: #f6f8fa;
  border: 1px solid #e8e8e8;
  border-radius: 6px;
  padding: 12px;
  overflow-x: auto;
  font-size: 13px;
  line-height: 1.5;
  margin: 8px 0;
}

.message.user .bubble :deep(h2),
.message.user .bubble :deep(h3),
.message.user .bubble :deep(h4),
.message.user .bubble :deep(strong) {
  color: #fff;
}

.message.user .bubble :deep(blockquote) {
  background: rgba(255, 255, 255, 0.15);
  border-left-color: rgba(255, 255, 255, 0.5);
  color: rgba(255, 255, 255, 0.9);
}

.message.user .bubble :deep(code) {
  background: rgba(255, 255, 255, 0.2);
  border-color: rgba(255, 255, 255, 0.3);
}

/* 输入区域 */
.input-area {
  padding: 16px 20px 24px;
  background: #fff;
  border-top: 1px solid #e8e8e8;
  padding-bottom: calc(24px + env(safe-area-inset-bottom));
}

.input-wrapper {
  max-width: 800px;
  margin: 0 auto;
  display: flex;
  gap: 10px;
  align-items: flex-end;
}

.input-wrapper .el-textarea {
  flex: 1;
}

.send-btn {
  margin-bottom: 2px;
}

@media (max-width: 768px) {
  .message-list {
    padding: 12px 0;
  }

  .message {
    padding: 8px 12px;
  }

  .message .avatar {
    width: 36px;
    height: 36px;
    font-size: 14px;
  }

  .message .bubble {
    max-width: 80%;
    padding: 10px 14px;
    font-size: 14px;
  }

  .input-area {
    padding: 12px;
    padding-bottom: calc(12px + env(safe-area-inset-bottom));
  }

  .input-wrapper {
    gap: 8px;
  }

  .welcome {
    padding: 40px 16px;
  }

  .welcome h2 {
    font-size: 20px;
  }

  .welcome p {
    font-size: 14px;
  }

  .suggestions {
    gap: 6px;
  }

  .suggestion-tag {
    padding: 4px 10px;
    font-size: 12px;
  }
}

/* 打字动画 */
.typing-dots {
  display: flex;
  gap: 4px;
  padding: 4px 0;
}

.typing-dots span {
  width: 8px;
  height: 8px;
  background: #d9d9d9;
  border-radius: 50%;
  animation: bounce 1.4s infinite ease-in-out both;
}

.typing-dots span:nth-child(1) { animation-delay: -0.32s; }
.typing-dots span:nth-child(2) { animation-delay: -0.16s; }

@keyframes bounce {
  0%, 80%, 100% { transform: scale(0); }
  40% { transform: scale(1); }
}
</style>
