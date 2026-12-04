<script setup lang="ts">
import { computed } from "vue";
import { useRouter, useRoute } from "vue-router";
import { useAuthStore } from "@/stores/auth";
import { menuItems, type MenuItem } from "@/config/menu";
import { legacyBase } from "@/utils/request";

const emit = defineEmits<{
  (e: "navigate"): void;
}>();

const auth = useAuthStore();
const router = useRouter();
const route = useRoute();

function childVisible(c: MenuItem): boolean {
  if (c.superuserOnly && !auth.isSuperuser) return false;
  return !c.perm || auth.hasPerm(c.perm);
}

function topVisible(item: MenuItem): boolean {
  if (item.perm && !auth.hasPerm(item.perm)) return false;
  if (item.children) return item.children.some(childVisible);
  return true;
}

const visibleMenu = computed(() => menuItems.filter(topVisible));

function menuIndex(item: MenuItem): string {
  if (item.routeName) {
    const qs = item.routeQuery
      ? new URLSearchParams(item.routeQuery).toString()
      : "";
    return qs ? `${item.routeName}?${qs}` : item.routeName;
  }
  if (item.legacyPath) return "legacy:" + item.legacyPath;
  return item.title;
}

function onSelect(index: string) {
  // 先通知外层（移动端抽屉需要立即收起），再做跳转
  emit("navigate");
  if (index.startsWith("legacy:")) {
    window.open(legacyBase + index.slice("legacy:".length), "_blank");
    return;
  }
  const [name, qs] = index.split("?");
  router.push({
    name,
    query: qs ? Object.fromEntries(new URLSearchParams(qs)) : {},
  });
}

const activeIndex = computed(() => {
  const name = (route.name as string) || "";
  if (!name) return "";

  // 当前路由 + query，与菜单 index 采用同样的序列化方式
  const qs = new URLSearchParams();
  for (const [key, value] of Object.entries(route.query)) {
    if (typeof value === "string") qs.append(key, value);
  }
  const full = qs.toString() ? `${name}?${qs.toString()}` : name;

  const indices: string[] = [];
  for (const item of visibleMenu.value) {
    if (item.children) {
      indices.push(...item.children.filter(childVisible).map(menuIndex));
    } else {
      indices.push(menuIndex(item));
    }
  }

  if (indices.includes(full)) return full;
  // 同一页面的子视图在页面内切换时 query 可能不同，回退到该路由的默认菜单项
  return (
    indices.find((i) => i === name) ??
    indices.find((i) => i.startsWith(`${name}?`)) ??
    name
  );
});
</script>

<template>
  <el-menu
    :default-active="activeIndex"
    class="layout-menu"
    @select="onSelect"
  >
    <template v-for="item in visibleMenu" :key="item.title">
      <!-- 含子菜单 -->
      <el-sub-menu v-if="item.children" :index="item.title">
        <template #title>
          <el-icon v-if="item.icon"><component :is="item.icon" /></el-icon>
          <span>{{ item.title }}</span>
        </template>
        <el-menu-item
          v-for="c in item.children.filter(childVisible)"
          :key="c.title"
          :index="menuIndex(c)"
        >
          {{ c.title }}
        </el-menu-item>
      </el-sub-menu>
      <!-- 单项 -->
      <el-menu-item v-else :index="menuIndex(item)">
        <el-icon v-if="item.icon"><component :is="item.icon" /></el-icon>
        <span>{{ item.title }}</span>
      </el-menu-item>
    </template>
  </el-menu>
</template>

<style scoped lang="scss">
// 深色侧边栏菜单样式（桌面侧栏与移动端抽屉共用）
.layout-menu {
  border-right: none;
  background: transparent;
  padding: 10px 10px 16px;

  :deep(.el-menu-item),
  :deep(.el-sub-menu__title) {
    height: 42px;
    line-height: 42px;
    margin-bottom: 3px;
    border-radius: 9px;
    font-size: 13.5px;
    color: var(--dbshield-nav-text);
    transition: background var(--dbshield-transition),
      color var(--dbshield-transition), box-shadow var(--dbshield-transition);
  }
  :deep(.el-menu-item:hover),
  :deep(.el-sub-menu__title:hover) {
    background: rgba(148, 163, 184, 0.12);
    color: #fff;
  }
  :deep(.el-menu-item.is-active) {
    background: linear-gradient(90deg, #2563eb 0%, #3b82f6 100%);
    color: #fff;
    font-weight: 600;
    box-shadow: 0 6px 16px rgba(37, 99, 235, 0.32),
      inset 0 0 0 1px rgba(147, 197, 253, 0.18);
  }
  :deep(.el-sub-menu .el-menu) {
    background: transparent;
  }
  :deep(.el-sub-menu .el-menu-item) {
    height: 38px;
    line-height: 38px;
    font-size: 13px;
    margin-left: 2px;
    margin-right: 2px;
  }
}
</style>
