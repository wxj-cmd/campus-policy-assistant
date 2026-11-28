<template>
  <div class="register-container">
    <div class="register-card">
      <div class="register-header">
        <h1>📝 注册账号</h1>
        <p>攀枝花学院智能政策助手</p>
      </div>

      <el-form
        ref="formRef"
        :model="form"
        :rules="rules"
        class="register-form"
        @keyup.enter="handleRegister"
      >
        <el-form-item prop="username">
          <el-input v-model="form.username" placeholder="学号 / 工号" :prefix-icon="User" size="large" />
        </el-form-item>

        <el-form-item prop="display_name">
          <el-input v-model="form.display_name" placeholder="真实姓名" :prefix-icon="Edit" size="large" />
        </el-form-item>

        <el-form-item prop="college">
          <el-select v-model="form.college" placeholder="选择学院/部门" size="large" style="width: 100%">
            <el-option label="土木与建筑工程学院" value="土木与建筑工程学院" />
            <el-option label="智能制造学院" value="智能制造学院" />
            <el-option label="数学与计算机学院" value="数学与计算机学院" />
            <el-option label="电气信息工程学院" value="电气信息工程学院" />
            <el-option label="生物与化学工程学院" value="生物与化学工程学院" />
            <el-option label="经济与管理学院" value="经济与管理学院" />
            <el-option label="人文社科学院" value="人文社科学院" />
            <el-option label="外国语学院" value="外国语学院" />
            <el-option label="艺术学院" value="艺术学院" />
            <el-option label="马克思主义学院" value="马克思主义学院" />
            <el-option label="体育部" value="体育部" />
            <el-option label="信息中心" value="信息中心" />
            <el-option label="教务处" value="教务处" />
            <el-option label="学生处" value="学生处" />
            <el-option label="其他" value="其他" />
          </el-select>
        </el-form-item>

        <el-alert
          title="注册账号默认为学生权限；教职工账号请联系管理员开通"
          type="info"
          :closable="false"
          show-icon
          style="margin-bottom: 18px"
        />

        <el-form-item prop="password">
          <el-input
            v-model="form.password"
            type="password"
            placeholder="密码（至少6位）"
            :prefix-icon="Lock"
            size="large"
            show-password
          />
        </el-form-item>

        <el-form-item prop="confirm_password">
          <el-input
            v-model="form.confirm_password"
            type="password"
            placeholder="确认密码"
            :prefix-icon="Lock"
            size="large"
            show-password
          />
        </el-form-item>

        <el-form-item>
          <el-button type="primary" size="large" class="register-btn" :loading="loading" @click="handleRegister">
            注 册
          </el-button>
        </el-form-item>

        <div class="register-footer">
          <span>已有账号？</span>
          <el-link type="primary" @click="$router.push('/login')">立即登录</el-link>
        </div>
      </el-form>
    </div>
  </div>
</template>

<script setup>
import { ref, reactive } from 'vue'
import { useRouter } from 'vue-router'
import { User, Lock, Edit } from '@element-plus/icons-vue'
import { useAuthStore } from '@/stores/auth'
import { ElMessage } from 'element-plus'

const router = useRouter()
const authStore = useAuthStore()
const formRef = ref(null)
const loading = ref(false)

const form = reactive({
  username: '',
  display_name: '',
  college: '',
  password: '',
  confirm_password: '',
})

const validateConfirm = (rule, value, callback) => {
  if (value !== form.password) {
    callback(new Error('两次输入的密码不一致'))
  } else {
    callback()
  }
}

const rules = {
  username: [{ required: true, message: '请输入学号/工号', trigger: 'blur' }],
  display_name: [{ required: true, message: '请输入真实姓名', trigger: 'blur' }],
  college: [{ required: true, message: '请选择学院/部门', trigger: 'change' }],
  password: [
    { required: true, message: '请输入密码', trigger: 'blur' },
    { min: 6, message: '密码长度不能少于6位', trigger: 'blur' },
  ],
  confirm_password: [
    { required: true, message: '请确认密码', trigger: 'blur' },
    { validator: validateConfirm, trigger: 'blur' },
  ],
}

async function handleRegister() {
  const valid = await formRef.value.validate().catch(() => {})
  if (!valid) return

  loading.value = true
  try {
    const result = await authStore.register({
      username: form.username,
      password: form.password,
      display_name: form.display_name,
      college: form.college,
    })

    if (result.success) {
      ElMessage.success('注册成功，请登录')
      router.push('/login')
    } else {
      ElMessage.error(result.message || '注册失败')
    }
  } catch (e) {
    const msg = e.response?.data?.detail || '注册失败，请稍后重试'
    ElMessage.error(msg)
  } finally {
    loading.value = false
  }
}
</script>

<style scoped>
.register-container {
  min-height: 100vh;
  display: flex;
  justify-content: center;
  align-items: center;
  background: linear-gradient(135deg, #667eea 0%, #764ba2 100%);
  padding: 40px 0;
}

.register-card {
  background: white;
  padding: 40px;
  border-radius: 16px;
  width: 480px;
  box-shadow: 0 20px 60px rgba(0, 0, 0, 0.3);
}

.register-header {
  text-align: center;
  margin-bottom: 24px;
}

.register-header h1 {
  font-size: 24px;
  color: #333;
  margin-bottom: 4px;
}

.register-header p {
  font-size: 14px;
  color: #999;
}

.register-btn {
  width: 100%;
}

.register-footer {
  text-align: center;
  font-size: 14px;
  color: #999;
}
</style>
