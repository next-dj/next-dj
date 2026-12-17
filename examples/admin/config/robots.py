from next.seo import RobotsRule


AI_TRAINING = ("GPTBot", "ClaudeBot", "Google-Extended", "CCBot")

rules = [RobotsRule(user_agent=AI_TRAINING, disallow="/")]
