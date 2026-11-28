<template>
  <div class="admin-layout">
    <!-- 顶部导航 -->
    <div class="admin-header">
      <h2>⚙️ 后台管理</h2>
      <div class="admin-header-right">
        <el-tag v-if="authStore.isSuperAdmin" type="danger">超级管理员</el-tag>
        <el-tag v-else type="warning">管理员</el-tag>
        <el-button text @click="$router.push('/chat')">← 返回问答</el-button>
        <el-button text type="danger" @click="handleLogout">退出登录</el-button>
      </div>
    </div>

    <!-- 标签页 -->
    <div class="admin-body">
      <el-tabs v-model="activeTab" type="border-card" class="admin-tabs">
        <!-- 用户管理 -->
        <el-tab-pane label="👥 用户管理" name="users">
          <div class="tab-toolbar">
            <el-input
              v-model="userKeyword"
              placeholder="搜索用户名/姓名/学院"
              :prefix-icon="Search"
              clearable
              style="width: 300px"
              @input="searchUsers"
            />
            <el-select v-model="userRoleFilter" placeholder="角色" clearable @change="searchUsers">
              <el-option label="学生" value="student" />
              <el-option label="教师" value="teacher" />
              <el-option label="管理员" value="admin" />
            </el-select>
            <el-select v-model="userStatusFilter" placeholder="状态" clearable @change="searchUsers">
              <el-option label="正常" value="active" />
              <el-option label="已禁用" value="disabled" />
            </el-select>
          </div>

          <el-table :data="users" stripe style="width: 100%" v-loading="userLoading">
            <el-table-column prop="id" label="ID" width="60" />
            <el-table-column prop="username" label="学号/工号" width="120" />
            <el-table-column prop="display_name" label="姓名" width="100" />
            <el-table-column prop="college" label="学院/部门" width="160" />
            <el-table-column prop="role" label="角色" width="100">
              <template #default="{ row }">
                <el-tag v-if="row.role === 'super_admin'" type="danger" size="small">超级管理员</el-tag>
                <el-tag v-else-if="row.role === 'admin'" type="warning" size="small">管理员</el-tag>
                <el-tag v-else-if="row.role === 'teacher'" type="primary" size="small">教师</el-tag>
                <el-tag v-else size="info">学生</el-tag>
              </template>
            </el-table-column>
            <el-table-column prop="status" label="状态" width="80">
              <template #default="{ row }">
                <el-tag :type="row.status === 'active' ? 'success' : 'danger'" size="small">
                  {{ row.status === 'active' ? '正常' : '禁用' }}
                </el-tag>
              </template>
            </el-table-column>
            <el-table-column prop="created_at" label="注册时间" width="160" />
            <el-table-column label="操作" width="200" fixed="right">
              <template #default="{ row }">
                <el-button
                  size="small"
                  @click="viewUserConversations(row.username)"
                >
                  对话记录
                </el-button>
                <el-button
                  v-if="row.role !== 'super_admin'"
                  size="small"
                  :type="row.status === 'active' ? 'warning' : 'success'"
                  @click="toggleUserStatus(row)"
                >
                  {{ row.status === 'active' ? '禁用' : '启用' }}
                </el-button>
                <el-button
                  v-if="authStore.isSuperAdmin && row.role !== 'super_admin'"
                  size="small"
                  type="primary"
                  @click="showRoleDialog(row)"
                >
                  改角色
                </el-button>
              </template>
            </el-table-column>
          </el-table>

          <div class="pagination">
            <el-pagination
              v-model:current-page="userPage"
              :page-size="20"
              :total="userTotal"
              layout="total, prev, pager, next"
              @current-change="loadUsers"
            />
          </div>
        </el-tab-pane>

        <!-- 审计日志 -->
        <el-tab-pane label="📋 审计日志" name="logs">
          <div class="tab-toolbar">
            <el-select v-model="logActionFilter" placeholder="操作类型" clearable @change="searchLogs">
              <el-option label="登录" value="login" />
              <el-option label="注册" value="register" />
              <el-option label="问答" value="chat" />
              <el-option label="删除对话" value="delete_conversation" />
              <el-option label="管理操作" value="admin_action" />
            </el-select>
            <el-input
              v-model="logUsernameFilter"
              placeholder="用户名"
              clearable
              style="width: 200px"
              @input="searchLogs"
            />
          </div>

          <el-table :data="logs" stripe style="width: 100%" v-loading="logLoading">
            <el-table-column prop="id" label="ID" width="60" />
            <el-table-column prop="username" label="用户" width="100" />
            <el-table-column prop="action" label="操作" width="120">
              <template #default="{ row }">
                <el-tag size="small">
                  {{ actionMap[row.action] || row.action }}
                </el-tag>
              </template>
            </el-table-column>
            <el-table-column prop="detail" label="详情" min-width="300">
              <template #default="{ row }">
                <code class="log-detail">{{ JSON.stringify(row.detail) }}</code>
              </template>
            </el-table-column>
            <el-table-column prop="ip_address" label="IP" width="130" />
            <el-table-column prop="created_at" label="时间" width="160" />
          </el-table>

          <div class="pagination">
            <el-pagination
              v-model:current-page="logPage"
              :page-size="20"
              :total="logTotal"
              layout="total, prev, pager, next"
              @current-change="loadLogs"
            />
          </div>
        </el-tab-pane>

        <!-- 对话查看 -->
        <el-tab-pane label="💬 对话查看" name="conversations">
          <div class="tab-toolbar">
            <el-input
              v-model="convUsername"
              placeholder="输入用户名查看对话"
              :prefix-icon="Search"
              style="width: 300px"
              @keyup.enter="searchUserConversations"
            />
            <el-button type="primary" @click="searchUserConversations">查询</el-button>
          </div>

          <div v-if="convList.length > 0" class="conv-list">
            <el-card
              v-for="conv in convList"
              :key="conv.id"
              class="conv-card"
              shadow="hover"
              @click="viewConversationDetail(conv.id)"
            >
              <div class="conv-card-title">{{ conv.title }}</div>
              <div class="conv-card-meta">
                <span>创建: {{ conv.created_at }}</span>
                <span>更新: {{ conv.updated_at }}</span>
              </div>
            </el-card>
          </div>

          <div v-if="convDetail" class="conv-detail">
            <el-divider />
            <h3>对话详情</h3>
            <div class="conv-messages">
              <div v-for="(msg, i) in convDetail.messages" :key="i" class="conv-msg" :class="msg.role">
                <div class="msg-label">{{ msg.role === 'user' ? '👤 用户' : '🤖 助手' }}</div>
                <div class="msg-content">{{ msg.content }}</div>
                <div class="msg-time">{{ msg.created_at }}</div>
              </div>
            </div>
          </div>
        </el-tab-pane>
      </el-tabs>
    </div>

    <!-- 修改角色对话框 -->
    <el-dialog v-model="roleDialogVisible" title="修改用户角色" width="400px">
      <el-radio-group v-model="newRole">
        <el-radio value="student">学生</el-radio>
        <el-radio value="teacher">教师</el-radio>
        <el-radio value="admin">管理员</el-radio>
      </el-radio-group>
      <template #footer>
        <el-button @click="roleDialogVisible = false">取消</el-button>
        <el-button type="primary" @click="confirmRoleChange">确定</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { ref, onMounted } from 'vue'
import { useRouter } from 'vue-router'
import { Search } from '@element-plus/icons-vue'
import { useAuthStore } from '@/stores/auth'
import { adminApi } from '@/api'
import { ElMessage } from 'element-plus'

const router = useRouter()
const authStore = useAuthStore()

const activeTab = ref('users')

// 用户管理
const users = ref([])
const userTotal = ref(0)
const userPage = ref(1)
const userLoading = ref(false)
const userKeyword = ref('')
const userRoleFilter = ref('')
const userStatusFilter = ref('')

// 审计日志
const logs = ref([])
const logTotal = ref(0)
const logPage = ref(1)
const logLoading = ref(false)
const logActionFilter = ref('')
const logUsernameFilter = ref('')

// 对话查看
const convUsername = ref('')
const convList = ref([])
const convDetail = ref(null)

// 角色修改
const roleDialogVisible = ref(false)
const newRole = ref('student')
const targetUser = ref(null)

const actionMap = {
  login: '登录',
  register: '注册',
  chat: '问答',
  delete_conversation: '删除对话',
  admin_action: '管理操作',
}

// 加载用户列表
async function loadUsers() {
  userLoading.value = true
  try {
    const res = await adminApi.listUsers({
      page: userPage.value,
      page_size: 20,
      role: userRoleFilter.value || undefined,
      status: userStatusFilter.value || undefined,
      keyword: userKeyword.value,
    })
    users.value = res.data.items
    userTotal.value = res.data.total
  } catch {
    ElMessage.error('加载用户列表失败')
  } finally {
    userLoading.value = false
  }
}

function searchUsers() {
  userPage.value = 1
  loadUsers()
}

// 切换用户状态
async function toggleUserStatus(row) {
  const newStatus = row.status === 'active' ? 'disabled' : 'active'
  try {
    await adminApi.updateUserStatus(row.id, newStatus)
    ElMessage.success(newStatus === 'active' ? '已启用' : '已禁用')
    loadUsers()
  } catch {
    ElMessage.error('操作失败')
  }
}

// 修改角色
function showRoleDialog(row) {
  targetUser.value = row
  newRole.value = row.role === 'super_admin' ? 'admin' : row.role
  roleDialogVisible.value = true
}

async function confirmRoleChange() {
  try {
    await adminApi.updateUserRole(targetUser.value.id, newRole.value)
    ElMessage.success('角色已更新')
    roleDialogVisible.value = false
    loadUsers()
  } catch {
    ElMessage.error('操作失败')
  }
}

// 查看用户对话
async function viewUserConversations(username) {
  convUsername.value = username
  activeTab.value = 'conversations'
  await searchUserConversations()
}

async function searchUserConversations() {
  if (!convUsername.value) return
  try {
    const res = await adminApi.getUserConversations(convUsername.value)
    convList.value = res.data.conversations
    convDetail.value = null
  } catch {
    ElMessage.error('查询失败')
  }
}

async function viewConversationDetail(convId) {
  try {
    const res = await adminApi.getConversationDetail(convId)
    convDetail.value = res.data
  } catch {
    ElMessage.error('加载对话详情失败')
  }
}

// 加载审计日志
async function loadLogs() {
  logLoading.value = true
  try {
    const res = await adminApi.getLogs({
      page: logPage.value,
      page_size: 20,
      action: logActionFilter.value || undefined,
      username: logUsernameFilter.value || undefined,
    })
    logs.value = res.data.items
    logTotal.value = res.data.total
  } catch {
    ElMessage.error('加载审计日志失败')
  } finally {
    logLoading.value = false
  }
}

function searchLogs() {
  logPage.value = 1
  loadLogs()
}

function handleLogout() {
  authStore.logout()
  router.push('/login')
}

onMounted(() => {
  loadUsers()
  loadLogs()
})
</script>

<style scoped>
.admin-layout {
  height: 100vh;
  display: flex;
  flex-direction: column;
  background: #f5f7fa;
}

.admin-header {
  height: 56px;
  background: #fff;
  border-bottom: 1px solid #e8e8e8;
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 0 20px;
  flex-shrink: 0;
}

.admin-header h2 {
  font-size: 18px;
  color: #333;
}

.admin-header-right {
  display: flex;
  align-items: center;
  gap: 12px;
}

.admin-body {
  flex: 1;
  padding: 16px;
  overflow: auto;
}

.admin-tabs {
  height: 100%;
}

.tab-toolbar {
  display: flex;
  gap: 12px;
  margin-bottom: 16px;
  flex-wrap: wrap;
}

.pagination {
  margin-top: 16px;
  display: flex;
  justify-content: flex-end;
}

.log-detail {
  font-size: 12px;
  color: #666;
  background: #f5f7fa;
  padding: 2px 6px;
  border-radius: 4px;
  word-break: break-all;
}

.conv-list {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(300px, 1fr));
  gap: 12px;
}

.conv-card {
  cursor: pointer;
}

.conv-card-title {
  font-size: 15px;
  color: #333;
  margin-bottom: 8px;
  font-weight: 500;
}

.conv-card-meta {
  font-size: 12px;
  color: #999;
  display: flex;
  gap: 16px;
}

.conv-detail {
  margin-top: 16px;
}

.conv-detail h3 {
  font-size: 16px;
  color: #333;
  margin-bottom: 16px;
}

.conv-messages {
  max-height: 500px;
  overflow-y: auto;
}

.conv-msg {
  padding: 12px;
  margin-bottom: 8px;
  border-radius: 8px;
  background: #f5f7fa;
}

.conv-msg.user {
  border-left: 3px solid #667eea;
}

.conv-msg.assistant {
  border-left: 3px solid #52c41a;
}

.msg-label {
  font-size: 12px;
  color: #999;
  margin-bottom: 4px;
}

.msg-content {
  font-size: 14px;
  color: #333;
  line-height: 1.6;
  white-space: pre-wrap;
}

.msg-time {
  font-size: 11px;
  color: #ccc;
  margin-top: 4px;
}
</style>
