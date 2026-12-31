// 会员路由与管理端共用的组件组；登录页不需要这些控件。
import {Alert, Badge, Checkbox, Divider, Empty, InputNumber, Layout, Menu, Popconfirm, Radio, Select, Space, Tabs, Tag, Tooltip} from 'ant-design-vue';
import 'ant-design-vue/es/alert/style/css';
import 'ant-design-vue/es/badge/style/css';
import 'ant-design-vue/es/divider/style/css';
// 与表格内部的依赖顺序一致，会员首页和首次打开表格时复用同一份样式。
import 'ant-design-vue/es/empty/style/css';
import 'ant-design-vue/es/radio/style/css';
import 'ant-design-vue/es/checkbox/style/css';
import 'ant-design-vue/es/spin/style/css';
import 'ant-design-vue/es/input-number/style/css';
import 'ant-design-vue/es/layout/style/css';
import 'ant-design-vue/es/menu/style/css';
import 'ant-design-vue/es/popconfirm/style/css';
import 'ant-design-vue/es/select/style/css';
import 'ant-design-vue/es/space/style/css';
import 'ant-design-vue/es/tabs/style/css';
import 'ant-design-vue/es/tag/style/css';
import 'ant-design-vue/es/tooltip/style/css';

export default [Alert, Badge, Checkbox, Divider, Empty, InputNumber, Layout, Menu, Popconfirm, Radio, Select, Space, Tabs, Tag, Tooltip];
