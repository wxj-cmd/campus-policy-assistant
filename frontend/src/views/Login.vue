<template>
  <div class="auth-page">
    <!-- 左侧品牌区 -->
    <aside class="brand-panel">
      <img class="brand-bg" src="@/assets/brand/login-bg.jpg" alt="攀枝花学院校园" />
      <div class="brand-overlay"></div>
      <div class="brand-content">
        <BrandMark light />
        <div class="brand-hero">
          <h1>攀小智</h1>
          <p class="slogan">有问必查，政策可溯</p>
          <p class="intro">基于学校官方制度文件的智能政策助手，快速、准确地为您解答学籍、教学、奖助、人事等各类政策问题。</p>
        </div>
        <div class="brand-foot">
          <div class="feature"><ShieldCheck :size="15" /> 官方文件依据</div>
          <div class="feature"><BookOpen :size="15" /> 来源可查可溯</div>
          <div class="feature"><Lock :size="15" /> 权限分级保护</div>
        </div>
      </div>
      <p class="copyright">© 攀枝花学院 · 智能政策助手</p>
    </aside>

    <!-- 右侧表单区 -->
    <main class="form-panel">
      <div class="form-card">
        <div class="mobile-brand"><BrandMark /></div>
        <h2>登录账号</h2>
        <p class="subtitle">请使用学号或工号登录</p>

        <form @submit.prevent="handleLogin">
          <label class="field">
            <span>学号 / 工号</span>
            <div class="input-wrap" :class="{ focus: focused === 'username' }">
              <User :size="17" />
              <input v-model="form.username" placeholder="请输入学号或工号" autocomplete="username"
                @focus="focused = 'username'" @blur="focused = ''" />
            </div>
          </label>

          <label class="field">
            <span>密码</span>
            <div class="input-wrap" :class="{ focus: focused === 'password' }">
              <LockKeyhole :size="17" />
              <input v-model="form.password" :type="showPassword ? 'text' : 'password'"
                placeholder="请输入密码" autocomplete="current-password"
                @focus="focused = 'password'" @blur="focused = ''" />
              <button type="button" class="eye" @click="showPassword = !showPassword" :aria-label="showPassword ? '隐藏密码' : '显示密码'">
                <EyeOff v-if="showPassword" :size="17" /><Eye v-else :size="17" />
              </button>
            </div>
          </label>

          <label class="field">
            <span>人机验证</span>
            <div class="captcha-row">
              <div class="input-wrap captcha-input" :class="{ focus: focused === 'captcha' }">
                <ShieldQuestion :size="17" />
                <input v-model="form.captcha" placeholder="请输入计算结果" inputmode="numeric"
                  @focus="focused = 'captcha'" @blur="focused = ''" />
              </div>
              <button type="button" class="captcha-q" @click="generateCaptcha" title="点击更换">
                {{ captchaQuestion }}
              </button>
            </div>
          </label>

          <button type="submit" class="submit-btn" :disabled="loading">
            <LoaderCircle v-if="loading" :size="18" class="spin" />
            <span>{{ loading ? '登录中…' : '登 录' }}</span>
          </button>
        </form>

        <div class="form-foot">
          <span>还没有账号？</span>
          <router-link to="/register">立即注册</router-link>
        </div>
        <p class="tip">忘记密码请联系所在学院管理员</p>
      </div>
    </main>
  </div>
</template>

<script setup>
import { ref, reactive, onMounted } from 'vue'
import { useRouter } from 'vue-router'
import { User, LockKeyhole, Eye, EyeOff, ShieldQuestion, ShieldCheck, BookOpen, Lock, LoaderCircle } from 'lucide-vue-next'
import BrandMark from '@/components/BrandMark.vue'
import { useAuthStore } from '@/stores/auth'
import { success, error } from '@/utils/toast'

const router = useRouter()
const auth = useAuthStore()
const loading = ref(false)
const showPassword = ref(false)
const focused = ref('')

const captchaQuestion = ref('')
const captchaAnswer = ref(0)
function generateCaptcha() {
  const a = Math.floor(Math.random() * 20) + 1
  const b = Math.floor(Math.random() * 20) + 1
  const op = ['+', '-', '×'][Math.floor(Math.random() * 3)]
  captchaQuestion.value = `${a} ${op} ${b} = ?`
  captchaAnswer.value = op === '+' ? a + b : op === '-' ? a - b : a * b
}

const form = reactive({ username: '', password: '', captcha: '' })

async function handleLogin() {
  if (!form.username.trim() || !form.password) return error('请输入学号/工号和密码')
  if (parseInt(form.captcha) !== captchaAnswer.value) {
    error('验证码错误，请重新输入')
    form.captcha = ''
    generateCaptcha()
    return
  }
  loading.value = true
  try {
    await auth.login(form.username.trim(), form.password)
    success('登录成功')
    router.push('/chat')
  } catch (e) {
    error(e.response?.data?.detail || '登录失败，请检查账号密码')
    form.captcha = ''
    generateCaptcha()
  } finally {
    loading.value = false
  }
}

onMounted(generateCaptcha)
</script>

<style scoped>
.auth-page { display: flex; min-height: 100vh; background: var(--color-surface); }

/* 品牌区 */
.brand-panel { position: relative; width: 45%; max-width: 640px; min-width: 380px; overflow: hidden; background: var(--color-brand-deep); color: #fff; }
.brand-bg { position: absolute; inset: 0; width: 100%; height: 100%; object-fit: cover; }
.brand-overlay { position: absolute; inset: 0; background: linear-gradient(180deg, rgba(15,45,92,.82) 0%, rgba(15,45,92,.62) 45%, rgba(15,45,92,.9) 100%); }
.brand-content { position: relative; z-index: 1; height: 100%; display: flex; flex-direction: column; padding: var(--space-8) var(--space-10); }
.brand-hero { margin: auto 0; }
.brand-hero h1 { font-size: 44px; margin: 0 0 8px; font-weight: 600; letter-spacing: 2px; }
.slogan { font-size: 18px; color: rgba(255,255,255,.9); margin: 0 0 var(--space-5); letter-spacing: 1px; }
.intro { font-size: var(--text-base); line-height: 1.9; color: rgba(255,255,255,.72); max-width: 420px; margin: 0; }
.brand-foot { display: flex; gap: var(--space-5); flex-wrap: wrap; }
.feature { display: flex; align-items: center; gap: 6px; font-size: var(--text-sm); color: rgba(255,255,255,.8); }
.copyright { position: relative; z-index: 1; font-size: var(--text-xs); color: rgba(255,255,255,.5); margin: var(--space-5) 0 0; }

/* 表单区 */
.form-panel { flex: 1; display: flex; align-items: center; justify-content: center; padding: var(--space-8); }
.form-card { width: 100%; max-width: 380px; }
.mobile-brand { display: none; }
.form-card h2 { font-size: var(--text-2xl); margin: 0 0 6px; color: var(--color-brand-deep); font-weight: 600; }
.subtitle { color: var(--color-text-secondary); margin: 0 0 var(--space-8); font-size: var(--text-base); }

.field { display: block; margin-bottom: var(--space-5); }
.field > span { display: block; font-size: var(--text-sm); color: var(--color-text); font-weight: 500; margin-bottom: 8px; }
.input-wrap { display: flex; align-items: center; gap: 10px; height: 46px; padding: 0 13px; border: 1px solid var(--color-border); border-radius: var(--radius-sm); background: var(--color-surface); transition: border-color var(--duration-fast), box-shadow var(--duration-fast); }
.input-wrap:focus-within, .input-wrap.focus { border-color: var(--color-primary); box-shadow: 0 0 0 3px rgba(47,95,224,.08); }
.input-wrap > svg { color: var(--color-text-tertiary); flex-shrink: 0; }
.input-wrap input { flex: 1; min-width: 0; border: none; outline: none; background: transparent; font-size: var(--text-base); }
.input-wrap input::placeholder { color: var(--color-text-tertiary); }
.eye { display: flex; color: var(--color-text-tertiary); }
.eye:hover { color: var(--color-text-secondary); }
.captcha-row { display: flex; gap: 10px; }
.captcha-input { flex: 1; }
.captcha-q { min-width: 104px; padding: 0 10px; border: 1px solid var(--color-primary-100); border-radius: var(--radius-sm); background: var(--color-primary-50); color: var(--color-primary); font-family: var(--font-mono); font-size: var(--text-base); font-weight: 600; letter-spacing: 1px; cursor: pointer; white-space: nowrap; }
.captcha-q:hover { background: var(--color-primary-100); }

.submit-btn { width: 100%; height: 46px; margin-top: var(--space-2); display: flex; align-items: center; justify-content: center; gap: 8px; background: var(--color-primary); color: #fff; border-radius: var(--radius-sm); font-size: var(--text-md); font-weight: 500; transition: background var(--duration-fast); }
.submit-btn:hover:not(:disabled) { background: var(--color-primary-hover); }
.submit-btn:disabled { opacity: .6; cursor: not-allowed; }
.spin { animation: spin .8s linear infinite; }
@keyframes spin { to { transform: rotate(360deg); } }

.form-foot { margin-top: var(--space-6); text-align: center; font-size: var(--text-sm); color: var(--color-text-secondary); }
.form-foot a { color: var(--color-primary); font-weight: 500; margin-left: 4px; }
.tip { text-align: center; font-size: var(--text-xs); color: var(--color-text-tertiary); margin-top: var(--space-5); }

@media (max-width: 900px) {
  .brand-panel { display: none; }
  .form-panel { padding: var(--space-5); align-items: flex-start; padding-top: 10vh; }
  .mobile-brand { display: block; margin-bottom: var(--space-8); }
}
</style>
