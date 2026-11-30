<template>
  <div class="auth-page">
    <aside class="brand-panel">
      <img class="brand-bg" src="@/assets/brand/login-bg.jpg" alt="攀枝花学院校园" />
      <div class="brand-overlay"></div>
      <div class="brand-content">
        <BrandMark light />
        <div class="brand-hero">
          <h1>攀小智</h1>
          <p class="slogan">有问必查，政策可溯</p>
          <p class="intro">注册后即可查询与您身份匹配的学校制度文件。教师与管理员权限请联系所在学院管理员开通。</p>
        </div>
      </div>
      <p class="copyright">© 攀枝花学院 · 智能政策助手</p>
    </aside>

    <main class="form-panel">
      <div class="form-card">
        <div class="mobile-brand"><BrandMark /></div>
        <h2>注册账号</h2>
        <p class="subtitle">填写以下信息完成注册</p>

        <form @submit.prevent="handleRegister">
          <label class="field">
            <span>学号 / 工号</span>
            <div class="input-wrap"><User :size="17" /><input v-model="form.username" placeholder="请输入学号或工号" autocomplete="username" /></div>
          </label>
          <label class="field">
            <span>真实姓名</span>
            <div class="input-wrap"><BadgeCheck :size="17" /><input v-model="form.display_name" placeholder="请输入真实姓名" /></div>
          </label>
          <label class="field">
            <span>学院 / 部门</span>
            <div class="input-wrap select-wrap">
              <GraduationCap :size="17" />
              <select v-model="form.college">
                <option value="" disabled>请选择学院 / 部门</option>
                <option v-for="c in colleges" :key="c" :value="c">{{ c }}</option>
              </select>
              <ChevronDown :size="15" class="select-arrow" />
            </div>
          </label>
          <div class="field-row">
            <label class="field">
              <span>密码</span>
              <div class="input-wrap"><LockKeyhole :size="17" /><input v-model="form.password" type="password" placeholder="至少 6 位" autocomplete="new-password" /></div>
            </label>
            <label class="field">
              <span>确认密码</span>
              <div class="input-wrap"><LockKeyhole :size="17" /><input v-model="form.confirm_password" type="password" placeholder="再次输入密码" autocomplete="new-password" /></div>
            </label>
          </div>
          <div class="strength" v-if="form.password">
            <div class="strength-bar"><i :class="strengthClass"></i></div>
            <span>{{ strengthText }}</span>
          </div>
          <label class="agree">
            <input type="checkbox" v-model="agreed" />
            <span>我已阅读并同意 <a href="#" @click.prevent="showTerms = true">用户协议</a> 与 <a href="#" @click.prevent="showTerms = true">隐私政策</a></span>
          </label>
          <button type="submit" class="submit-btn" :disabled="loading">
            <LoaderCircle v-if="loading" :size="18" class="spin" />
            <span>{{ loading ? '注册中…' : '注 册' }}</span>
          </button>
        </form>

        <div class="form-foot">
          <span>已有账号？</span>
          <router-link to="/login">返回登录</router-link>
        </div>
      </div>
    </main>

    <Teleport to="body">
      <div v-if="showTerms" class="modal-mask" @click.self="showTerms = false">
        <div class="modal">
          <h3>用户协议与隐私政策</h3>
          <p>本系统为攀枝花学院校内政策问答服务，仅面向本校师生开放。您承诺所提交的账号信息真实有效，并合法使用本系统。</p>
          <p>系统依据学校官方制度文件生成回答，AI 生成内容仅供参考，具体以学校正式发布文件为准。您的提问与对话记录将用于服务改进与审计，我们不会向无关第三方披露个人信息。</p>
          <button class="btn-primary" @click="showTerms = false">我已了解</button>
        </div>
      </div>
    </Teleport>
  </div>
</template>

<script setup>
import { ref, reactive, computed } from 'vue'
import { useRouter } from 'vue-router'
import { User, BadgeCheck, GraduationCap, LockKeyhole, ChevronDown, LoaderCircle } from 'lucide-vue-next'
import BrandMark from '@/components/BrandMark.vue'
import { useAuthStore } from '@/stores/auth'
import { success, error } from '@/utils/toast'

const router = useRouter()
const auth = useAuthStore()
const loading = ref(false)
const agreed = ref(false)
const showTerms = ref(false)

const colleges = [
  '数学与计算机学院', '电子信息学院', '机械工程学院', '材料科学与工程学院',
  '土木与建筑工程学院', '化学工程学院', '生物与食品工程学院', '经济管理学院',
  '外国语学院', '文学与传媒学院', '艺术学院', '体育学院', '马克思主义学院',
  '医学院', '能源与动力工程学院', '交通与车辆工程学院', '继续教育学院', '其他部门',
]

const form = reactive({ username: '', display_name: '', college: '', password: '', confirm_password: '' })

const strengthText = computed(() => {
  const p = form.password
  if (p.length < 6) return '密码过短'
  if (p.length < 10) return '强度一般，建议包含字母和数字'
  return '强度较好'
})
const strengthClass = computed(() => form.password.length < 6 ? 'weak' : form.password.length < 10 ? 'medium' : 'strong')

async function handleRegister() {
  if (!form.username.trim() || !form.display_name.trim() || !form.college) return error('请填写完整信息')
  if (form.password.length < 6) return error('密码至少 6 位')
  if (form.password !== form.confirm_password) return error('两次密码不一致')
  if (!agreed.value) return error('请先阅读并同意用户协议')

  loading.value = true
  try {
    await auth.register({
      username: form.username.trim(), display_name: form.display_name.trim(),
      college: form.college, password: form.password,
    })
    success('注册成功，请登录')
    router.push('/login')
  } catch (e) {
    error(e.response?.data?.detail || '注册失败，请稍后重试')
  } finally {
    loading.value = false
  }
}
</script>

<style scoped>
.auth-page { display: flex; min-height: 100vh; background: var(--color-surface); }
.brand-panel { position: relative; width: 45%; max-width: 640px; min-width: 380px; overflow: hidden; background: var(--color-brand-deep); color: #fff; }
.brand-bg { position: absolute; inset: 0; width: 100%; height: 100%; object-fit: cover; }
.brand-overlay { position: absolute; inset: 0; background: linear-gradient(180deg, rgba(15,45,92,.82), rgba(15,45,92,.62) 45%, rgba(15,45,92,.9)); }
.brand-content { position: relative; z-index: 1; height: 100%; display: flex; flex-direction: column; padding: var(--space-8) var(--space-10); }
.brand-hero { margin: auto 0; }
.brand-hero h1 { font-size: 44px; margin: 0 0 8px; font-weight: 600; letter-spacing: 2px; }
.slogan { font-size: 18px; color: rgba(255,255,255,.9); margin: 0 0 var(--space-5); }
.intro { font-size: var(--text-base); line-height: 1.9; color: rgba(255,255,255,.72); max-width: 420px; }
.copyright { position: relative; z-index: 1; font-size: var(--text-xs); color: rgba(255,255,255,.5); margin: var(--space-5) 0 0; }

.form-panel { flex: 1; display: flex; align-items: center; justify-content: center; padding: var(--space-8); }
.form-card { width: 100%; max-width: 460px; }
.mobile-brand { display: none; }
.form-card h2 { font-size: var(--text-2xl); margin: 0 0 6px; color: var(--color-brand-deep); }
.subtitle { color: var(--color-text-secondary); margin: 0 0 var(--space-6); }
.field { display: block; margin-bottom: var(--space-4); flex: 1; min-width: 0; }
.field > span { display: block; font-size: var(--text-sm); font-weight: 500; margin-bottom: 7px; }
.field-row { display: flex; gap: var(--space-3); }
.input-wrap { display: flex; align-items: center; gap: 10px; height: 44px; padding: 0 12px; border: 1px solid var(--color-border); border-radius: var(--radius-sm); transition: border-color var(--duration-fast), box-shadow var(--duration-fast); }
.input-wrap:focus-within { border-color: var(--color-primary); box-shadow: 0 0 0 3px rgba(47,95,224,.08); }
.input-wrap > svg { color: var(--color-text-tertiary); flex-shrink: 0; }
.input-wrap input, .input-wrap select { flex: 1; min-width: 0; border: none; outline: none; background: transparent; font-size: var(--text-base); }
.input-wrap input::placeholder { color: var(--color-text-tertiary); }
.select-wrap select { appearance: none; cursor: pointer; }
.select-arrow { color: var(--color-text-tertiary); }
.strength { display: flex; align-items: center; gap: 10px; margin: -6px 0 var(--space-4); font-size: var(--text-xs); color: var(--color-text-tertiary); }
.strength-bar { flex: 1; height: 3px; background: var(--color-divider); border-radius: var(--radius-full); overflow: hidden; }
.strength-bar i { display: block; height: 100%; border-radius: var(--radius-full); transition: width var(--duration); }
.strength-bar i.weak { width: 30%; background: var(--color-danger); }
.strength-bar i.medium { width: 60%; background: var(--color-warning); }
.strength-bar i.strong { width: 100%; background: var(--color-success); }
.agree { display: flex; align-items: flex-start; gap: 8px; font-size: var(--text-sm); color: var(--color-text-secondary); margin: var(--space-2) 0 var(--space-5); cursor: pointer; line-height: 1.6; }
.agree input { margin-top: 3px; accent-color: var(--color-primary); }
.agree a { color: var(--color-primary); }
.submit-btn { width: 100%; height: 46px; display: flex; align-items: center; justify-content: center; gap: 8px; background: var(--color-primary); color: #fff; border-radius: var(--radius-sm); font-size: var(--text-md); }
.submit-btn:hover:not(:disabled) { background: var(--color-primary-hover); }
.submit-btn:disabled { opacity: .6; cursor: not-allowed; }
.spin { animation: spin .8s linear infinite; }
@keyframes spin { to { transform: rotate(360deg); } }
.form-foot { margin-top: var(--space-5); text-align: center; font-size: var(--text-sm); color: var(--color-text-secondary); }
.form-foot a { color: var(--color-primary); font-weight: 500; margin-left: 4px; }

.modal-mask { position: fixed; inset: 0; z-index: 3000; background: rgba(15,28,48,.42); display: flex; align-items: center; justify-content: center; padding: 20px; }
.modal { background: #fff; border-radius: var(--radius-lg); padding: var(--space-6); max-width: 520px; box-shadow: var(--shadow-lg); }
.modal h3 { margin: 0 0 var(--space-4); font-size: var(--text-lg); }
.modal p { color: var(--color-text-secondary); font-size: var(--text-sm); line-height: 1.8; }
.btn-primary { margin-top: var(--space-3); padding: 9px 20px; background: var(--color-primary); color: #fff; border-radius: var(--radius-sm); }

@media (max-width: 900px) { .brand-panel { display: none; } .form-panel { padding: 24px; align-items: flex-start; padding-top: 6vh; } .mobile-brand { display: block; margin-bottom: var(--space-6); } .field-row { flex-direction: column; gap: 0; } }
</style>
