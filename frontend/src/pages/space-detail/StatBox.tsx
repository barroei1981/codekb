import Box from "@cloudscape-design/components/box";

export function StatBox({ label, value, detail }: { label: string; value: any; detail: string }) {
  return <div><Box variant="awsui-key-label">{label}</Box><Box variant="h1">{value}</Box><Box color="text-body-secondary">{detail}</Box></div>;
}
