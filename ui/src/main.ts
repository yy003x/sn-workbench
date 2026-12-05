import { createApp } from "vue";
import CenterApp from "./center-app.vue";
import { browserHost, centerHost } from "./host.ts";
import "./styles/theme.css";

createApp(CenterApp).provide(centerHost, browserHost()).mount("#app");
