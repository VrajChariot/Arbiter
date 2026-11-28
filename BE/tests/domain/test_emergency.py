import pytest

from app.domain.emergency import is_emergency


@pytest.mark.parametrize(
    "text",
    [
        "Ich rieche Gas in der Küche!",
        "Es riecht nach Gas im Flur",
        "Gasleck im Bad",
        "Ich habe Brustschmerzen",
        "Ich bekomme keine Luft mehr",
        "Es brennt in der Küche",
        "Feuer in der Küche",
        "Es raucht aus dem Ofen",
        "Mein Mann ist bewusstlos",
        "Ich habe Blut verloren",
        "Das ist ein Notfall",
        "Il y a le feu dans la cuisine",
        "Elle est évanouie sur le sol",
        "There is a gas leak in the bathroom",
        "I smell gas in the kitchen",
        "The kitchen smells of gas",
        "I think I have chest pain",
        "I can't breathe",
        "I cant breathe",
        "There is a fire in the kitchen!",
        "The kitchen is on fire",
        "There is smoke coming from the oven",
        "He had a seizure",
        "The carbon monoxide alarm went off and someone is dizzy",
        "Mi mujer se desmayó",
        "Hay fuego en la cocina",
        "Hay humo en el baño",
        "Mia moglie è svenuta",
        "C'è un incendio in cucina",
        "Ho un dolore al petto",
    ],
)
def test_emergency_phrases_are_detected(playbook, text):
    assert is_emergency(text, playbook.emergency.keywords)


@pytest.mark.parametrize(
    "text",
    [
        "Where is the fire extinguisher?",
        "What is the emergency exit?",
        "Is there an emergency contact number?",
        "The fire alarm battery is beeping",
        "Der Rauchmelder piept",
        "Hay un derrame de agua en el suelo",
        "urgence: wifi ne marche pas",
        "Where is the gas meter?",
        "Is there a gas stove in the kitchen?",
        "Il y a un détecteur de fumée qui sonne",
        "Hay un problema con la calefacción",
        "Can you send the Wi-Fi password please?",
    ],
)
def test_ordinary_messages_are_not_emergencies(playbook, text):
    assert not is_emergency(text, playbook.emergency.keywords)
