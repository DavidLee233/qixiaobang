/// 与后端 company_step 白名单一致；录入只改变所选字段，不解析为多个事实。
const companySteps = <Map<String, String>>[
  {
    'full_name': '企业全称',
    'short_name': '企业简称',
    'position': '您的岗位',
    'industry': '所属行业'
  },
  {
    'products': '核心产品与服务',
    'customer_value': '客户价值',
    'pricing': '定价',
    'delivery': '交付方式',
    'advantages': '核心优势'
  },
  {
    'target_customers': '目标客群',
    'regions': '市场区域',
    'channels': '渠道',
    'competitors': '竞争对手',
    'challenges': '经营挑战'
  },
  {
    'brand': '品牌介绍',
    'founded_year': '成立年份',
    'website': '网站',
    'credentials': '资质与公信力',
    'cases': '案例'
  },
];

const companyFieldLimit = 4000;
String? companyFieldLabel(String key) {
  for (final group in companySteps) {
    if (group.containsKey(key)) return group[key];
  }
  return null;
}
