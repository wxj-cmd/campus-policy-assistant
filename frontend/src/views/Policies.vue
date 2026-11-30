<template>
  <div class="policy-page">
    <header class="topbar">
      <div class="topbar-left">
        <router-link to="/chat" class="back-link"><ArrowLeft :size="17" /> 返回问答</router-link>
        <span class="divider"></span>
        <h1>政策文件浏览</h1>
      </div>
      <div class="topbar-right">
        <RoleTag :role="auth.role" />
        <span class="scope-note">当前身份可查看 {{ scopeText }}</span>
      </div>
    </header>

    <div class="policy-body">
      <!-- 分类侧栏 -->
      <aside class="category-bar">
        <div class="cat-title">政策分类</div>
        <button class="cat-item" :class="{ active: activeCat === '全部' }" @click="activeCat = '全部'">
          <LayoutGrid :size="15" /> 全部文件 <span class="cat-count">{{ policies.length }}</span>
        </button>
        <button v-for="cat in categories" :key="cat.name" class="cat-item" :class="{ active: activeCat === cat.name }" @click="activeCat = cat.name">
          <component :is="cat.icon" :size="15" /> {{ cat.name }}
          <span class="cat-count">{{ countFor(cat.name) }}</span>
        </button>
      </aside>

      <!-- 内容区 -->
      <main class="policy-main">
        <div class="page-hero">
          <div>
            <h2>学校制度文件库</h2>
            <p>共收录 {{ policies.length }} 份制度文件，依据您的身份展示可访问内容</p>
          </div>
          <div class="search-box">
            <Search :size="16" />
            <input v-model="keyword" placeholder="搜索文件名称或关键词" />
            <button v-if="keyword" @click="keyword = ''"><X :size="14" /></button>
          </div>
        </div>

        <div v-if="loading" class="loading-wrap"><PageLoading text="正在加载文件列表…" /></div>
        <template v-else>
          <div v-if="filtered.length" class="doc-grid">
            <div v-for="doc in filtered" :key="doc.source" class="doc-card" @click="openDetail(doc)">
              <div class="doc-icon" :class="fileTypeClass(doc.source)"><FileText :size="22" /></div>
              <div class="doc-content">
                <div class="doc-name" :title="doc.source">{{ cleanName(doc.source) }}</div>
                <div class="doc-tags">
                  <span class="type-tag">{{ fileType(doc.source) }}</span>
                  <span class="chunk-tag">{{ doc.chunks }} 个片段</span>
                  <span v-if="doc.permission === 'teacher'" class="perm-tag teacher">教师可见</span>
                  <span v-else class="perm-tag">公开</span>
                </div>
              </div>
              <ChevronRight :size="17" class="doc-arrow" />
            </div>
          </div>
          <EmptyState v-else title="未找到匹配文件" description="试试更换关键词或切换分类" />
        </template>
      </main>

      <!-- 详情抽屉 -->
      <Transition name="drawer">
        <div v-if="detail.visible" class="drawer-mask" @click="detail.visible = false">
          <aside class="detail-drawer" @click.stop>
            <div class="drawer-head">
              <div class="drawer-title truncate" :title="detail.name">{{ detail.name }}</div>
              <button class="icon-btn" @click="detail.visible = false"><X :size="19" /></button>
            </div>
            <div class="drawer-body">
              <PageLoading v-if="detail.loading" text="正在加载文件片段…" />
              <template v-else>
              <div class="detail-meta">
                <span class="type-tag">{{ fileType(detail.name) }}</span>
                <span class="chunk-tag">{{ detail.chunks }} 个片段</span>
                <span v-if="detail.permission === 'teacher'" class="perm-tag teacher">教师可见</span>
                <span v-else class="perm-tag">公开</span>
              </div>
              <div class="detail-section-title">文件片段</div>
              <div v-for="(chunk, i) in detail.chunksList" :key="i" class="chunk-card">
                <div class="chunk-index">片段 {{ i + 1 }}</div>
                <div class="chunk-text">{{ chunk.content || chunk.text }}</div>
              </div>
              <EmptyState v-if="!detail.chunksList.length" title="暂无片段预览" />
              </template>
            </div>
            <div class="drawer-foot">
              <router-link :to="{ path: '/chat', query: { q: `请介绍${cleanName(detail.name)}的主要内容` } }" class="ask-btn">
                <MessageCircleQuestion :size="16" /> 就这份文件提问
              </router-link>
            </div>
          </aside>
        </div>
      </Transition>
    </div>
  </div>
</template>

<script setup>
import { ref, computed, onMounted } from 'vue'
import {
  ArrowLeft, Search, X, FileText, ChevronRight, LayoutGrid, GraduationCap, BookOpen,
  Award, Users, Wallet, Landmark, BusFront, MessageCircleQuestion,
} from 'lucide-vue-next'
import RoleTag from '@/components/RoleTag.vue'
import EmptyState from '@/components/EmptyState.vue'
import PageLoading from '@/components/PageLoading.vue'
import { useAuthStore } from '@/stores/auth'
import { policyApi } from '@/api'
import { error } from '@/utils/toast'

const auth = useAuthStore()
const policies = ref([])
const loading = ref(true)
const keyword = ref('')
const activeCat = ref('全部')

const categories = [
  { name: '学籍管理', icon: GraduationCap, keys: ['学籍', '学生管理', '转学', '退学', '休学'] },
  { name: '教学管理', icon: BookOpen, keys: ['教学', '课程', '考试', '实践', '毕业', '论文'] },
  { name: '奖助评优', icon: Award, keys: ['奖', '助', '评优', '奖学金', '资助', '荣誉'] },
  { name: '人事管理', icon: Users, keys: ['人事', '教师', '教职工', '职称', '聘任', '工资'] },
  { name: '财务资产', icon: Wallet, keys: ['财务', '报销', '收费', '资产', '经费'] },
  { name: '党建思政', icon: Landmark, keys: ['党建', '党委', '思想政治', '纪律', '党务'] },
  { name: '后勤服务', icon: BusFront, keys: ['后勤', '校园', '宿舍', '食堂', '安全', '医疗'] },
]

const scopeText = computed(() => auth.isAdmin ? '全部公开与教师文件' : auth.role === 'teacher' ? '公开与教师专属文件' : '公开文件')

function matchCategory(source, cat) { return cat.keys.some((k) => source.includes(k)) }
function countFor(catName) {
  if (catName === '全部') return policies.value.length
  const cat = categories.find((c) => c.name === catName)
  return cat ? policies.value.filter((p) => matchCategory(p.source, cat)).length : 0
}
const filtered = computed(() => {
  let list = policies.value
  if (activeCat.value !== '全部') {
    const cat = categories.find((c) => c.name === activeCat.value)
    if (cat) list = list.filter((p) => matchCategory(p.source, cat))
  }
  const kw = keyword.value.trim().toLowerCase()
  if (kw) list = list.filter((p) => p.source.toLowerCase().includes(kw))
  return list
})

const detail = ref({ visible: false, loading: false, name: '', source: '', chunks: 0, permission: '', chunksList: [] })
async function openDetail(doc) {
  detail.value = { visible: true, loading: true, name: doc.source, source: doc.source, chunks: doc.chunks, permission: doc.permission, chunksList: [] }
  try {
    const res = await policyApi.detail(doc.source)
    const data = res.data
    detail.value.chunksList = data.chunks || []
  } catch { error('加载文件详情失败') } finally { detail.value.loading = false }
}

function fileType(name) {
  const ext = (name || '').split('.').pop()?.toLowerCase()
  return ({ pdf: 'PDF', doc: 'DOC', docx: 'DOCX', txt: 'TXT', md: 'MD' })[ext] || '文档'
}
function fileTypeClass(name) { return `type-${fileType(name).toLowerCase()}` }
function cleanName(name) { return (name || '').replace(/\.(pdf|docx?|txt|md)$/i, '') }

async function loadPolicies() {
  loading.value = true
  try {
    const res = await policyApi.list()
    policies.value = res.data.policies || []
  } catch { error('加载政策文件失败') } finally { loading.value = false }
}
onMounted(loadPolicies)
</script>

<style scoped>
.policy-page { height: 100vh; display: flex; flex-direction: column; background: var(--color-bg); }
.topbar { height: var(--header-height); flex-shrink: 0; display: flex; align-items: center; justify-content: space-between; padding: 0 var(--space-6); background: var(--color-surface); border-bottom: 1px solid var(--color-border); }
.topbar-left { display: flex; align-items: center; gap: var(--space-3); }
.back-link { display: flex; align-items: center; gap: 6px; color: var(--color-text-secondary); font-size: var(--text-sm); }
.back-link:hover { color: var(--color-primary); text-decoration: none; }
.divider { width: 1px; height: 18px; background: var(--color-border); }
.topbar h1 { font-size: var(--text-md); font-weight: 500; margin: 0; }
.topbar-right { display: flex; align-items: center; gap: var(--space-3); }
.scope-note { font-size: var(--text-xs); color: var(--color-text-tertiary); }
.policy-body { flex: 1; display: flex; min-height: 0; }

.category-bar { width: 210px; flex-shrink: 0; background: var(--color-surface); border-right: 1px solid var(--color-border); padding: var(--space-4) var(--space-2); overflow-y: auto; }
.cat-title { font-size: var(--text-xs); color: var(--color-text-tertiary); padding: 0 var(--space-3) var(--space-3); font-weight: 500; }
.cat-item { display: flex; align-items: center; gap: 9px; width: 100%; padding: 9px var(--space-3); border-radius: var(--radius-sm); text-align: left; font-size: var(--text-sm); color: var(--color-text-secondary); }
.cat-item:hover { background: var(--color-surface-muted); }
.cat-item.active { background: var(--color-primary-50); color: var(--color-primary); font-weight: 500; }
.cat-count { margin-left: auto; font-size: var(--text-xs); color: var(--color-text-tertiary); }

.policy-main { flex: 1; min-width: 0; overflow-y: auto; padding: var(--space-6) var(--space-8); }
.page-hero { display: flex; align-items: flex-end; justify-content: space-between; gap: var(--space-5); margin-bottom: var(--space-6); }
.page-hero h2 { font-size: var(--text-xl); color: var(--color-brand-deep); margin: 0 0 4px; }
.page-hero p { font-size: var(--text-sm); color: var(--color-text-secondary); margin: 0; }
.search-box { display: flex; align-items: center; gap: 8px; width: 300px; height: 38px; padding: 0 12px; border: 1px solid var(--color-border); border-radius: var(--radius-sm); background: var(--color-surface); color: var(--color-text-tertiary); }
.search-box:focus-within { border-color: var(--color-primary); }
.search-box input { flex: 1; min-width: 0; border: none; outline: none; background: transparent; font-size: var(--text-sm); }
.search-box button { display: flex; color: var(--color-text-tertiary); }
.doc-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(290px, 1fr)); gap: var(--space-3); }
.doc-card { display: flex; align-items: center; gap: var(--space-3); padding: var(--space-4); background: var(--color-surface); border: 1px solid var(--color-border); border-radius: var(--radius-md); cursor: pointer; transition: all var(--duration-fast); }
.doc-card:hover { border-color: var(--color-primary); box-shadow: var(--shadow-sm); transform: translateY(-1px); }
.doc-icon { width: 40px; height: 40px; border-radius: var(--radius-sm); display: flex; align-items: center; justify-content: center; flex-shrink: 0; background: var(--color-danger-bg); color: var(--color-danger); }
.doc-icon.type-doc, .doc-icon.type-docx { background: var(--color-primary-50); color: var(--color-primary); }
.doc-icon.type-txt, .doc-icon.type-md { background: var(--color-surface-muted); color: var(--color-text-secondary); }
.doc-content { flex: 1; min-width: 0; }
.doc-name { font-size: var(--text-sm); font-weight: 500; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; margin-bottom: 6px; }
.doc-tags { display: flex; gap: 6px; flex-wrap: wrap; }
.type-tag, .chunk-tag, .perm-tag { font-size: 11px; padding: 1px 7px; border-radius: var(--radius-full); background: var(--color-surface-muted); color: var(--color-text-secondary); }
.perm-tag { background: #E8F6F1; color: #21805A; }
.perm-tag.teacher { background: var(--color-warning-bg); color: #A66C00; }
.doc-arrow { color: var(--color-text-tertiary); flex-shrink: 0; }
.loading-wrap { padding: var(--space-10); }

/* 抽屉 */
.drawer-mask { position: fixed; inset: 0; z-index: 500; background: rgba(15,28,48,.35); display: flex; justify-content: flex-end; }
.detail-drawer { width: min(560px, 100%); height: 100%; background: var(--color-surface); display: flex; flex-direction: column; box-shadow: var(--shadow-lg); }
.drawer-head { display: flex; align-items: center; justify-content: space-between; padding: var(--space-4) var(--space-5); border-bottom: 1px solid var(--color-border); }
.drawer-title { font-size: var(--text-md); font-weight: 500; }
.icon-btn { width: 32px; height: 32px; display: flex; align-items: center; justify-content: center; border-radius: var(--radius-sm); color: var(--color-text-secondary); }
.icon-btn:hover { background: var(--color-surface-muted); }
.drawer-body { flex: 1; overflow-y: auto; padding: var(--space-5); }
.detail-meta { display: flex; gap: 6px; margin-bottom: var(--space-5); }
.detail-section-title { font-size: var(--text-sm); font-weight: 500; margin-bottom: var(--space-3); }
.chunk-card { padding: var(--space-3); border: 1px solid var(--color-border); border-radius: var(--radius-sm); margin-bottom: var(--space-3); background: var(--color-surface); }
.chunk-index { font-size: var(--text-xs); color: var(--color-primary); font-weight: 500; margin-bottom: 6px; }
.chunk-text { font-size: var(--text-sm); color: var(--color-text-secondary); line-height: 1.75; white-space: pre-wrap; }
.drawer-foot { padding: var(--space-4) var(--space-5); border-top: 1px solid var(--color-border); }
.ask-btn { display: flex; align-items: center; justify-content: center; gap: 8px; height: 40px; background: var(--color-primary); color: #fff; border-radius: var(--radius-sm); font-size: var(--text-sm); }
.ask-btn:hover { background: var(--color-primary-hover); color: #fff; text-decoration: none; }
.drawer-enter-active, .drawer-leave-active { transition: opacity var(--duration); }
.drawer-enter-active .detail-drawer, .drawer-leave-active .detail-drawer { transition: transform var(--duration) var(--ease); }
.drawer-enter-from, .drawer-leave-to { opacity: 0; }
.drawer-enter-from .detail-drawer, .drawer-leave-to .detail-drawer { transform: translateX(100%); }

@media (max-width: 800px) { .category-bar { display: none; } .policy-main { padding: var(--space-4); } .page-hero { flex-direction: column; align-items: stretch; } .search-box { width: 100%; } }
</style>
