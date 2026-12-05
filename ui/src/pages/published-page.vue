<script setup lang="ts">
import { onMounted, ref } from "vue";
import AppBar from "../components/app-bar.vue";
import { initialProject, projectApi, useCenterHost } from "../host.ts";
import { readCenter } from "../services/center-client.ts";
const host = useCenterHost(), name = ref(""), html = ref(""), file = ref(""), error = ref("");
onMounted(async () => {
  try {
    const data = await readCenter(host, "/api/designer/publication", { id: host.currentUrl().searchParams.get("id") }, new AbortController().signal);
    name.value = String(data.name); html.value = String(data.html); file.value = projectApi("/api/expert-files/" + encodeURIComponent(String(data.fileId)), initialProject(host.currentUrl()));
  } catch (cause) { error.value = cause instanceof Error ? cause.message : String(cause); }
});
</script>
<template>
  <AppBar />
  <main class="page"><p v-if="error" role="alert">{{ error }}</p>
    <article v-if="file" class="panel pad"><h1>{{ name }}</h1>
      <a class="link" :href="file" download>下载原文件</a>
      <div v-if="html" class="published-body" v-html="html"></div>
    </article>
  </main>
</template>
<style scoped>
.page { max-width: 58rem; margin: 2rem auto; padding: 0 1rem; }
.published-body { overflow-wrap: anywhere; }
.published-body :deep(img) { max-width: 100%; }
</style>
