export interface Design {
  title: string;
  stages: {
    id: string;
    name?: string;
    runner: string;
    steps: { id: string; skill: string; instruction: string; output: string }[];
  }[];
}
