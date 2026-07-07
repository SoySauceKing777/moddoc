from framework import ModDocFramework


framework = ModDocFramework()

query = input(
    "\nEnter Prompt:\n> "
)

context = framework.run(query)

print("\n")
print("="*60)

print(context.documentation)

print("="*60)