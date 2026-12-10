from django.template import Library


register = Library()


@register.simple_tag(name="component")
def component(name: str) -> str:
    return name.upper()


@register.filter(name="next_page")
def next_page(value: str) -> str:
    return value


@register.simple_tag
def shout(text: str) -> str:
    return text.upper()
