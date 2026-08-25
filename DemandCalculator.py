def calculateSanfayansUnits(num_flats, min_rooms, max_rooms):
    units = {1: 2, 2: 2, 3: 3, 4: 3.5, 5: 4}
    distribution = {1: 0.41, 2: 0.24, 3: 0.23, 4: 0.09, 5: 0.03}
    selected_rooms = range(min_rooms, max_rooms + 1)

    selected_distribution_sum = sum(distribution[rooms] for rooms in selected_rooms)

    total = 0

    for rooms in selected_rooms:
        adjusted_share = distribution[rooms] / selected_distribution_sum
        flats_of_this_type = num_flats * adjusted_share
        total += flats_of_this_type * units[rooms]

    return total

while True:
    try:
        num_flats_input =input("Enter the number of flats or 'quit' to exit: ")
        if num_flats_input.lower() == 'quit':
            break
        num_flats = int(num_flats_input)
        max_rooms_input = input("Enter the maximum number of rooms or 'quit' to exit: ")
        if max_rooms_input.lower() == 'quit':
            break
        max_rooms = int(max_rooms_input)
        if num_flats <= 0 or max_rooms <= 0:
            raise ValueError("Both numbers must be positive integers.")
        min_rooms_input = input("Enter the minimum number of rooms or 'quit' to exit: ")
        if min_rooms_input.lower() == 'quit':
            break
        min_rooms = int(min_rooms_input)
        result = calculateSanfayansUnits(num_flats, min_rooms, max_rooms)
        print(f"The calculated units are: {result:.2f}")
    except ValueError:
        print(f"Please enter a valid number or 'quit'")

   

