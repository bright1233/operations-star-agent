<script setup lang="ts">
withDefaults(defineProps<{
  title: string
  description?: string
  eyebrow?: string
}>(), {
  description: "",
  eyebrow: "运营星 / X OPERATIONS",
})
</script>

<template>
  <header class="app-page-header">
    <div class="app-page-heading">
      <span class="app-page-eyebrow">{{ eyebrow }}</span>
      <h2>{{ title }}</h2>
      <p v-if="description">{{ description }}</p>
    </div>
    <div v-if="$slots.actions" class="app-page-actions">
      <slot name="actions" />
    </div>
  </header>
</template>
