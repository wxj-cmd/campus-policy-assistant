<template>
  <div class="login-container">
    <div class="login-card">
      <div class="login-header">
        <h1>🎓 攀枝花学院</h1>
        <p>智能政策助手</p>
      </div>

      <el-form
        ref="formRef"
        :model="form"
        :rules="rules"
        class="login-form"
        @keyup.enter="handleLogin"
      >
        <el-form-item prop="username">
          <el-input
            v-model="form.username"
            placeholder="学号 / 工号"
            :prefix-icon="User"
            size="large"
          />
        </el-form-item>

        <el-form-item prop="password">
          <el-input
            v-model="form.password"
            type="password"
            placeholder="密码"
            :prefix-icon="Lock"
            size="large"
            show-password
          />
        </el-form-item>

        <!-- AI 人机验证 -->
        <el-form-item prop="captcha">
          <div class="captcha-box">
            <div class="captcha-question">
              <el-icon :size="20"><Monitor /></el-icon>
              <span>请完成人机验证：<strong>{{ captchaQuestion }}</strong></span>
            </div>
            <el-input
              v-model="form.captcha"
              :placeholder="`请输入计算结果`"
              size="large"
            />
          </div>
        </el-form-item>

        <el-form-item>
          <el-button
            type="primary"
            size="large"
            class="login-btn"
            :loading="loading"
            @click="handleLogin"
          >
            登 录
          </el-button>
        </el-form-item>

        <div class="login-footer">
          <span>还没有账号？</span>
          <el-link type="primary" @click="$router.push('/register')">立即注册</el-link>
        </div>
      </el-form>
    </div>
  </div>
</template>

<script setup>
import { ref, reactive, onMounted } from 'vue'
import { useRouter } from 'vue-router'
import { User, Lock, Monitor } from '@element-plus/icons-vue'
import { useAuthStore } from '@/stores/auth'
import { ElMessage } from 'element-plus'

const router = useRouter()
const authStore = useAuthStore()
const formRef = ref(null)
const loading = ref(false)

// AI 人机验证：随机算术题
const captchaQuestion = ref('')
const captchaAnswer = ref(0)

function generateCaptcha() {
  const a = Math.floor(Math.random() * 20) + 1
  const b = Math.floor(Math.random() * 20) + 1
  const ops = ['+', '-', '×']
  const op = ops[Math.floor(Math.random() * ops.length)]
  captchaQuestion.value = `${a} ${op} ${b} = ?`
  switch (op) {
    case '+': captchaAnswer.value = a + b; break
    case '-': captchaAnswer.value = a - b; break
    case '×': captchaAnswer.value = a * b; break
  }
}

const form = reactive({
  username: '',
  password: '',
  captcha: '',
})

const rules = {
  username: [{ required: true, message: '请输入学号/工号', trigger: 'blur' }],
  password: [{ required: true, message: '请输入密码', trigger: 'blur' }],
  captcha: [{ required: true, message: '请完成人机验证', trigger: 'blur' }],
}

async function handleLogin() {
  const valid = await formRef.value.validate().catch(() => {})
  if (!valid) return

  // 验证人机验证
  if (parseInt(form.captcha) !== captchaAnswer.value) {
    ElMessage.error('验证码错误，请重新输入')
    form.captcha = ''
    generateCaptcha()
    return
  }

  loading.value = true
  try {
    await authStore.login(form.username, form.password)
    ElMessage.success('登录成功')
    router.push('/chat')
  } catch (e) {
    const msg = e.response?.data?.detail || '登录失败'
    ElMessage.error(msg)
    generateCaptcha()
    form.captcha = ''
  } finally {
    loading.value = false
  }
}

onMounted(() => {
  generateCaptcha()
})
</script>

<style scoped>
.login-container {
  height: 100vh;
  display: flex;
  justify-content: center;
  align-items: center;
  background: linear-gradient(135deg, #667eea 0%, #764ba2 100%);
}

.login-card {
  background: white;
  padding: 40px;
  border-radius: 16px;
  width: 420px;
  box-shadow: 0 20px 60px rgba(0, 0, 0, 0.3);
}

.login-header {
  text-align: center;
  margin-bottom: 32px;
}

.login-header h1 {
  font-size: 24px;
  color: #333;
  margin-bottom: 4px;
}

.login-header p {
  font-size: 14px;
  color: #999;
}

.login-form {
  margin-top: 8px;
}

.login-btn {
  width: 100%;
}

.captcha-box {
  width: 100%;
}

.captcha-question {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 8px;
  padding: 10px 12px;
  background: #f5f7fa;
  border-radius: 8px;
  font-size: 14px;
  color: #666;
}

.captcha-question strong {
  color: #333;
  font-size: 16px;
}

.login-footer {
  text-align: center;
  font-size: 14px;
  color: #999;
}
</style>
