<template>
  <button @click="onClick">ok</button>
</template>

<script setup>
let count = 0;

function increment() {
  count += 1;
}

function onClick() {
  increment();
}
</script>
