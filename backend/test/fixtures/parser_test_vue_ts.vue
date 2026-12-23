<template>
  <div class="basket" @click="submitOrder">{{ total }}</div>
</template>

<script lang="ts">
import { sendOrder } from './parser_test_vue_helper';

export class Basket {
  total(prices: number[]): number {
    return prices.length;
  }
}

export function submitOrder(basket: Basket): void {
  const amount = basket.total([1, 2]);
  sendOrder(amount);
}
</script>

<script setup lang="ts">
function formatTotal(total: number): string {
  return `${total}`;
}
</script>

<style scoped>
.basket { color: red; }
</style>
