# Attribution

This work includes material from the System Reference Document 5.2.1 ("SRD 5.2.1") by Wizards of the Coast LLC, available at https://www.dndbeyond.com/srd. The SRD 5.2.1 is licensed under the Creative Commons Attribution 4.0 International License, available at https://creativecommons.org/licenses/by/4.0/legalcode.

## Changes from the SRD 5.2.1

- Equal Initiative is decided by the higher Dexterity modifier and then by a draw; under the SRD the players decide the order among tied characters and the Game Master any other tie.
- A player character who comes into an encounter with 0 hit points rolls Initiative as the others do; under the SRD whoever is Incapacitated then has Disadvantage.
- Surprise takes a whole side at once; the SRD looks at each combatant.
- Contests, where both sides roll and the higher total wins, and group checks, which pass when at least half of the group does, are additions; the SRD 5.2.1 has neither.
- A check names its outcome tiers, pass and fail, a contest's win, tie and lose, and a group check's group_pass and group_fail, so that a game can give each tier its own effects.
- The option `naturals_on_checks` set to `crit_tiers` makes a natural 20 pass and a natural 1 fail on every check; under the SRD they decide only attack rolls and count extra on a Death Saving Throw.
- Whether a melee attack is to knock its target out is chosen before the attack roll, and whoever is knocked out stays at 0 hit points; the SRD lets the attacker choose when the target would drop to 0, and leaves it with 1.
- Whoever wakes is on their feet at once; the SRD leaves them prone.
- Whoever comes into an encounter with 0 hit points is unconscious, and a player character also stable; where `npc_death_at_zero` is `yields`, a creature has given up instead.
- Whoever dodges is harder to hit also by someone it cannot see, and whoever is frightened has Disadvantage for as long as the one it fears has hit points; the SRD asks who sees whom.
- A condition ends with the encounter it was given in, death excepted.
- The options `death_saves`, `massive_damage`, `nonlethal_melee` and `npc_death_at_zero` let a game change what happens at 0 hit points; their defaults follow the SRD but for the points above.
- The option `opportunity_attacks` set to `false` leaves out Opportunity Attacks. A game can also put rules, actions, conditions and turns of its own in place of these in its `rules.yaml`.
- Movement and distance are counted in zones, where the SRD counts feet. A turn's movement takes someone to the next zone, a melee weapon reaches whoever stands in the same zone, a ranged weapon the next zone too, and two are within 5 feet of each other from the moment one attacks the other with a melee weapon until one of them moves.
- A player character's turn ends when its action is taken, so whoever wants to move does it first, unless `turn_ends_with_action` is `false`; the SRD lets the movement come before the action, after it or on both sides of it.
- Whoever withdraws gives up its action and its movement for one move that draws no Opportunity Attack; under the SRD the Disengage action covers all movement for the rest of the turn.
- A creature makes an Opportunity Attack only at one it is in melee with, and a player character only as a standing order, which its player gives beforehand and which waits for one or for whoever leaves the zone without withdrawing; both use a melee weapon they carry, while the SRD lets it be an Unarmed Strike too. The option `pc_reactions` set to `off` leaves the player characters' out.
- Whoever cannot act does not move, and whoever is grappled or restrained stays where it is but can still dodge; a grapple lasts until an effect ends it or the encounter does, while the SRD also ends it when the grappler is incapacitated or out of range, and lets the one held try to escape; whoever is frightened can move closer to what it fears; whoever is prone moves as far as others and does not stand up; exhaustion does not lower Speed.
- A creature with Multiattack makes all its attacks at one target, and those left when the target falls are lost; the SRD lets each attack have a target of its own.
- Heroic Inspiration is spent before a d20 Test that the announcer reads back and grants Advantage instead of a reroll; a second Heroic Inspiration passes to the next character without one.
- In a Short Rest each player character who is hurt spends as many Hit Point Dice as the missing hit points take on average, all at once, and regains at least 1 for each; the SRD lets the player decide after each roll.
- Every Hit Point Die is a d8, and a level adds 5 plus the Constitution modifier to the hit point maximum; under the SRD both follow the class, and the die can be rolled instead.
- The player characters gain levels together, when the game says so, and their hit points rise as much as the maximum; the SRD counts Experience Points and raises the maximum.
- A Long Rest also helps a player character who is alive with 0 hit points; the SRD asks for at least 1.
- A device that a rest recharges gets all its charges back when the rest ends; in the SRD many magic items regain them at dawn, some of them a rolled number.
- Nothing interrupts a rest, a Long Rest can follow at once on another, and it does not lower exhaustion, which ends with its encounter; the SRD has rules for the first, asks for 16 hours between two and lets each lower exhaustion by 1.
- The Dash, Help, Hide, Influence, Ready, Search, Study and Utilize actions, bonus actions and other reactions are not part of this version, nor are the conditions charmed, deafened, invisible, paralyzed and petrified. There is no action that stabilizes someone at 0 hit points, so a game that wants first aid adds its own.
- Weapons have no mastery properties, and nothing is made of Versatile, Loading, ammunition or long range.
